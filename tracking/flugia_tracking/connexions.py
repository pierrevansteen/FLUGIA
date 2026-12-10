"""Connexion des comptes publicitaires (Google Ads, Meta Ads) depuis les Paramétrages du Pilotage.

Parcours : bouton « Se connecter » -> page d'autorisation Google / Meta -> retour sur l'app (code + état signé) ->
échange du code contre un jeton -> choix du compte publicitaire dans la liste -> connecté.

Le jeton est chiffré (clé CONNEXIONS_KEY, présente dans les secrets Streamlit et GitHub) dans la table ui_connexions.
La collecte et l'onglet Publicité lisent d'abord cette table (apply_env / overrides), puis les secrets GitHub.
« Déconnecter » révoque l'accès chez Google / Meta, efface le jeton et désactive la plateforme, même si des accès
existent encore dans les secrets GitHub ; « Revenir aux accès GitHub » supprime la ligne.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets as _secrets
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import requests

TIMEOUT = 30
STATE_TTL = 30 * 60  # secondes pour revenir de la page d'autorisation
GOOGLE_SCOPE = "https://www.googleapis.com/auth/adwords"
META_SCOPES = "ads_read,ads_management,business_management"
META_VERSION = os.environ.get("META_ADS_API_VERSION", "v27.0")
GOOGLE_VERSION = os.environ.get("GOOGLE_ADS_API_VERSION", "v25")

PLATFORMS = {"google": "Google Ads", "meta": "Meta Ads"}
# Variables lues par la collecte et l'onglet Publicité, remplacées par une connexion faite dans l'app
ENV_KEYS = {
    "google": ("GOOGLE_ADS_CUSTOMER_ID", "GOOGLE_ADS_LOGIN_CUSTOMER_ID", "GOOGLE_ADS_REFRESH_TOKEN"),
    "meta": ("META_AD_ACCOUNT_ID", "META_ADS_ACCESS_TOKEN"),
}

SCHEMA = """CREATE TABLE IF NOT EXISTS ui_connexions (
    plateforme TEXT PRIMARY KEY,
    statut TEXT NOT NULL,
    compte_id TEXT,
    compte_nom TEXT,
    gestionnaire_id TEXT,
    jeton TEXT,
    comptes TEXT,
    expire_le TEXT,
    connecte_par TEXT,
    maj_le TEXT,
    erreur TEXT
)"""


class ConnexionError(RuntimeError):
    pass


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def init(db) -> None:
    """Crée la table si besoin. L'utilisateur de l'app n'a pas le droit de créer des tables : on vérifie d'abord."""
    try:
        db.query("SELECT plateforme FROM ui_connexions LIMIT 1")
        return
    except Exception:  # noqa: BLE001
        db.conn.rollback()
    db.execute(SCHEMA)
    db.commit()


# ------------------------------------------------------------------ chiffrement et état signé
def _key_bytes(key: str) -> bytes:
    return hashlib.sha256(("flugia-connexions:" + key).encode()).digest()


def _fernet(key: str):
    from cryptography.fernet import Fernet

    return Fernet(base64.urlsafe_b64encode(_key_bytes(key)))


def encrypt(key: str, value: str) -> str:
    return _fernet(key).encrypt(value.encode()).decode()


def decrypt(key: str, value: str) -> str:
    from cryptography.fernet import InvalidToken

    try:
        return _fernet(key).decrypt(value.encode()).decode()
    except InvalidToken as e:
        raise ConnexionError("jeton illisible : la clé CONNEXIONS_KEY a changé, reconnectez le compte") from e


def new_key() -> str:
    return _secrets.token_urlsafe(32)


def make_state(key: str, plateforme: str, ts: int | None = None) -> str:
    body = f"{plateforme}.{ts or int(time.time())}.{_secrets.token_urlsafe(8)}"
    sig = hmac.new(_key_bytes(key), body.encode(), hashlib.sha256).hexdigest()[:32]
    return f"{body}.{sig}"


def check_state(key: str, state: str) -> str:
    """Renvoie la plateforme si l'état est authentique et récent, sinon lève ConnexionError."""
    try:
        plateforme, ts, nonce, sig = state.split(".")
        ts_i = int(ts)
    except ValueError as e:
        raise ConnexionError("retour d'autorisation non reconnu") from e
    good = hmac.new(_key_bytes(key), f"{plateforme}.{ts}.{nonce}".encode(), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(good, sig) or plateforme not in PLATFORMS:
        raise ConnexionError("retour d'autorisation non reconnu")
    if time.time() - ts_i > STATE_TTL:
        raise ConnexionError("autorisation expirée : recommencez la connexion")
    return plateforme


# ------------------------------------------------------------------ table
def get(db, plateforme: str) -> dict | None:
    try:
        rows = db.query("SELECT * FROM ui_connexions WHERE plateforme = ?", (plateforme,))
    except Exception:  # noqa: BLE001  (table absente : aucune connexion faite dans l'app)
        try:
            db.conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        return None
    if not rows:
        return None
    r = dict(rows[0])
    try:
        r["comptes"] = json.loads(r["comptes"]) if r.get("comptes") else []
    except ValueError:
        r["comptes"] = []
    return r


def _save(db, plateforme: str, **fields) -> None:
    cur = get(db, plateforme) or {}
    row = {k: cur.get(k) for k in ("statut", "compte_id", "compte_nom", "gestionnaire_id", "jeton", "comptes",
                                   "expire_le", "connecte_par", "erreur")}
    row.update(fields)
    if isinstance(row.get("comptes"), list):
        row["comptes"] = json.dumps(row["comptes"], ensure_ascii=False)
    db.execute("DELETE FROM ui_connexions WHERE plateforme = ?", (plateforme,))
    db.execute("INSERT INTO ui_connexions (plateforme, statut, compte_id, compte_nom, gestionnaire_id, jeton, comptes, "
               "expire_le, connecte_par, maj_le, erreur) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
               (plateforme, row["statut"], row["compte_id"], row["compte_nom"], row["gestionnaire_id"], row["jeton"],
                row["comptes"], row["expire_le"], row["connecte_par"], now(), row["erreur"]))
    db.commit()


def store_authorization(db, key: str, plateforme: str, token: str, comptes: list[dict], expire_le: str | None,
                        par: str | None) -> None:
    """Après l'autorisation : jeton chiffré + liste des comptes ; connecté d'office s'il n'y a qu'un compte."""
    if not comptes:
        raise ConnexionError("aucun compte publicitaire accessible avec cet utilisateur")
    _save(db, plateforme, statut="a_choisir", jeton=encrypt(key, token), comptes=comptes, expire_le=expire_le,
          connecte_par=par, compte_id=None, compte_nom=None, gestionnaire_id=None, erreur=None)
    if len(comptes) == 1:
        choose(db, plateforme, comptes[0]["id"])


def choose(db, plateforme: str, compte_id: str) -> dict:
    row = get(db, plateforme)
    if not row or not row.get("jeton"):
        raise ConnexionError("aucune autorisation en attente")
    acc = next((a for a in row["comptes"] if str(a["id"]) == str(compte_id)), None)
    if acc is None:
        raise ConnexionError("compte inconnu")
    _save(db, plateforme, statut="connecte", compte_id=str(acc["id"]), compte_nom=acc.get("nom"),
          gestionnaire_id=acc.get("gestionnaire"), erreur=None)
    return acc


def disconnect(db, key: str | None, plateforme: str, revoke: bool = True) -> str | None:
    """Révoque l'accès (au mieux), efface le jeton et bloque la plateforme. Renvoie un avertissement éventuel."""
    row = get(db, plateforme)
    warn = None
    if revoke and row and row.get("jeton") and key:
        try:
            token = decrypt(key, row["jeton"])
            if plateforme == "google":
                requests.post("https://oauth2.googleapis.com/revoke", params={"token": token}, timeout=TIMEOUT)
            else:
                requests.delete(f"https://graph.facebook.com/{META_VERSION}/me/permissions",
                                params={"access_token": token}, timeout=TIMEOUT)
        except Exception as e:  # noqa: BLE001
            warn = f"révocation non confirmée ({str(e)[:120]})"
    _save(db, plateforme, statut="deconnecte", jeton=None, comptes=[], expire_le=None, erreur=None)
    return warn


def reset(db, plateforme: str) -> None:
    """Oublie la connexion faite dans l'app : les secrets GitHub reprennent la main."""
    db.execute("DELETE FROM ui_connexions WHERE plateforme = ?", (plateforme,))
    db.commit()


# ------------------------------------------------------------------ variables pour la collecte et la publicité
def overrides(db, key: str | None) -> dict[str, str | None]:
    """Variables à imposer : valeur (connexion active) ou None (plateforme déconnectée dans l'app)."""
    out: dict[str, str | None] = {}
    for plateforme, names in ENV_KEYS.items():
        row = get(db, plateforme)
        if not row or row["statut"] == "a_choisir":
            continue
        if row["statut"] == "deconnecte":
            out.update({n: None for n in names})
            continue
        if not key or not row.get("jeton"):
            continue  # sans clé on ne peut pas lire le jeton : on laisse les secrets GitHub
        try:
            token = decrypt(key, row["jeton"])
        except ConnexionError:
            continue
        if plateforme == "google":
            out.update({"GOOGLE_ADS_CUSTOMER_ID": row["compte_id"], "GOOGLE_ADS_LOGIN_CUSTOMER_ID": row.get("gestionnaire_id"),
                        "GOOGLE_ADS_REFRESH_TOKEN": token})
        else:
            out.update({"META_AD_ACCOUNT_ID": row["compte_id"], "META_ADS_ACCESS_TOKEN": token})
    return out


def apply_env(db, environ=None, key: str | None = None) -> list[str]:
    """Applique les connexions de l'app à os.environ (collecte, workflow). Renvoie les plateformes concernées."""
    environ = os.environ if environ is None else environ
    key = key or environ.get("CONNEXIONS_KEY")
    done = []
    for name, value in overrides(db, key).items():
        if value is None:
            environ.pop(name, None)
        else:
            environ[name] = value
        done.append(name)
    return done


# ------------------------------------------------------------------ Google
def google_auth_url(client_id: str, redirect_uri: str, state: str) -> str:
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
        "client_id": client_id, "redirect_uri": redirect_uri, "response_type": "code", "scope": GOOGLE_SCOPE,
        "access_type": "offline", "prompt": "consent", "include_granted_scopes": "true", "state": state})


def google_exchange(code: str, client_id: str, client_secret: str, redirect_uri: str) -> dict:
    r = requests.post("https://oauth2.googleapis.com/token", data={
        "code": code, "client_id": client_id, "client_secret": client_secret, "redirect_uri": redirect_uri,
        "grant_type": "authorization_code"}, timeout=TIMEOUT)
    if r.status_code != 200:
        raise ConnexionError(f"Google a refusé l'échange du code ({r.text[:200]})")
    data = r.json()
    if not data.get("refresh_token"):
        raise ConnexionError("Google n'a pas fourni d'accès durable : retirez l'accès FLUGIA de votre compte Google puis recommencez")
    return data


def google_accounts(access_token: str, developer_token: str | None, version: str = GOOGLE_VERSION) -> list[dict]:
    """Comptes annonceurs accessibles (y compris ceux gérés via un compte administrateur)."""
    base = f"https://googleads.googleapis.com/{version}"
    head = {"Authorization": f"Bearer {access_token}"}
    if developer_token:
        head["developer-token"] = developer_token
    r = requests.get(f"{base}/customers:listAccessibleCustomers", headers=head, timeout=TIMEOUT)
    if r.status_code != 200:
        raise ConnexionError(f"Google Ads : liste des comptes impossible ({r.text[:200]})")
    found: dict[str, dict] = {}
    for res in r.json().get("resourceNames", []):
        root = res.split("/")[-1]
        q = ("SELECT customer_client.id, customer_client.descriptive_name, customer_client.manager, "
             "customer_client.level, customer_client.status FROM customer_client WHERE customer_client.level <= 1")
        rr = requests.post(f"{base}/customers/{root}/googleAds:search", headers={**head, "login-customer-id": root},
                           json={"query": q}, timeout=TIMEOUT)
        if rr.status_code != 200:
            continue  # compte suspendu ou sans accès : on l'ignore
        rows = rr.json().get("results", [])
        root_is_manager = any(str(x["customerClient"]["id"]) == root and x["customerClient"].get("manager") for x in rows)
        for x in rows:
            c = x["customerClient"]
            cid = str(c["id"])
            if c.get("manager") or c.get("status") not in (None, "ENABLED"):
                continue
            via = root if root_is_manager and cid != root else None
            if cid not in found or (found[cid]["gestionnaire"] and not via):
                found[cid] = {"id": cid, "nom": c.get("descriptiveName") or cid, "gestionnaire": via,
                              "detail": f"{cid[:3]}-{cid[3:6]}-{cid[6:]}" + (f" · via {via[:3]}-{via[3:6]}-{via[6:]}" if via else "")}
    return sorted(found.values(), key=lambda a: a["nom"].lower())


def google_refresh_access(refresh_token: str, client_id: str, client_secret: str) -> str:
    r = requests.post("https://oauth2.googleapis.com/token", data={
        "client_id": client_id, "client_secret": client_secret, "refresh_token": refresh_token,
        "grant_type": "refresh_token"}, timeout=TIMEOUT)
    if r.status_code != 200:
        raise ConnexionError(f"Google : jeton refusé ({r.text[:200]})")
    return r.json()["access_token"]


# ------------------------------------------------------------------ Meta
def meta_auth_url(app_id: str, redirect_uri: str, state: str, config_id: str | None = None) -> str:
    q = {"client_id": app_id, "redirect_uri": redirect_uri, "state": state, "response_type": "code"}
    q.update({"config_id": config_id} if config_id else {"scope": META_SCOPES})  # Facebook Login for Business
    return f"https://www.facebook.com/{META_VERSION}/dialog/oauth?" + urlencode(q)


def meta_exchange(code: str, app_id: str, app_secret: str, redirect_uri: str) -> dict:
    base = f"https://graph.facebook.com/{META_VERSION}/oauth/access_token"
    r = requests.get(base, params={"client_id": app_id, "client_secret": app_secret, "redirect_uri": redirect_uri,
                                   "code": code}, timeout=TIMEOUT)
    if r.status_code != 200:
        raise ConnexionError(f"Meta a refusé l'échange du code ({r.text[:200]})")
    short = r.json()["access_token"]
    r = requests.get(base, params={"grant_type": "fb_exchange_token", "client_id": app_id, "client_secret": app_secret,
                                   "fb_exchange_token": short}, timeout=TIMEOUT)
    data = r.json() if r.status_code == 200 else {"access_token": short}
    exp = data.get("expires_in")
    data["expire_le"] = (datetime.now(timezone.utc) + timedelta(seconds=int(exp))).isoformat(timespec="seconds") if exp else None
    return data


def meta_accounts(token: str) -> list[dict]:
    url = f"https://graph.facebook.com/{META_VERSION}/me/adaccounts"
    params = {"fields": "name,account_id,currency,account_status", "limit": 200, "access_token": token}
    out = []
    while url:
        r = requests.get(url, params=params, timeout=TIMEOUT)
        if r.status_code != 200:
            raise ConnexionError(f"Meta : liste des comptes impossible ({r.text[:200]})")
        data = r.json()
        for a in data.get("data", []):
            if a.get("account_status") not in (None, 1):  # 1 = actif
                continue
            out.append({"id": f"act_{a['account_id']}", "nom": a.get("name") or a["account_id"], "gestionnaire": None,
                        "detail": f"act_{a['account_id']} · {a.get('currency', '')}".strip(" ·")})
        url, params = data.get("paging", {}).get("next"), None
    return sorted(out, key=lambda a: a["nom"].lower())


# ------------------------------------------------------------------ retour d'autorisation (appelé par l'app)
def handle_callback(db, key: str, code: str, state: str, cfg, redirect_uri: str, par: str | None = None) -> str:
    """Termine la connexion après le retour de Google / Meta. cfg(nom) lit un secret. Renvoie la plateforme."""
    plateforme = check_state(key, state)
    init(db)
    if plateforme == "google":
        cid, csec = cfg("GOOGLE_ADS_CLIENT_ID"), cfg("GOOGLE_ADS_CLIENT_SECRET")
        if not (cid and csec):
            raise ConnexionError("secrets GOOGLE_ADS_CLIENT_ID et GOOGLE_ADS_CLIENT_SECRET manquants")
        data = google_exchange(code, cid, csec, redirect_uri)
        comptes = google_accounts(data["access_token"], cfg("GOOGLE_ADS_DEVELOPER_TOKEN"), cfg("GOOGLE_ADS_API_VERSION") or GOOGLE_VERSION)
        store_authorization(db, key, "google", data["refresh_token"], comptes, None, par)
    else:
        app_id, app_secret = meta_app(cfg)
        if not (app_id and app_secret):
            raise ConnexionError("secrets META_ADS_APP_ID et META_ADS_APP_SECRET manquants")
        data = meta_exchange(code, app_id, app_secret, redirect_uri)
        store_authorization(db, key, "meta", data["access_token"], meta_accounts(data["access_token"]), data.get("expire_le"), par)
    return plateforme


def meta_app(cfg) -> tuple[str | None, str | None]:
    return (cfg("META_ADS_APP_ID") or cfg("META_APP_ID"), cfg("META_ADS_APP_SECRET") or cfg("META_APP_SECRET"))
