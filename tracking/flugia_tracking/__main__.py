"""Point d'entrée : python -m flugia_tracking <commande>

  status       quelles sources sont configurées
  collect      collecte les données (par défaut les 7 derniers jours, re-collectés chaque nuit)
  run          collecte + KPIs + alertes + notification + tableau de bord (ce que lance GitHub Actions)
  presse       veille de 18h : actualité IA et sujets presse, fichier presse, veille X (lancée par GitHub Actions)
  dashboard    régénère le tableau de bord sans collecter
  test-notify  envoie un exemple d'alertes et de rapport PDF (données fictives) sur Slack / e-mail
  demo         remplit une base de démonstration et génère le tableau de bord (données fictives)
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import alerts as alerts_mod
from . import objectives as objectives_mod
from . import dashboard, kpis, notify
from .collectors import ALL_COLLECTORS
from .db import DB, ROOT


def load_dotenv():
    path = ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def use_connexions(db) -> None:
    """Comptes publicitaires connectés depuis les Paramétrages du Pilotage : prioritaires sur les secrets GitHub."""
    try:
        from . import connexions

        names = connexions.apply_env(db)
        if names:
            print("Connexions de l'app appliquées : " + ", ".join(sorted(names)))
        elif not os.environ.get("CONNEXIONS_KEY") and any((connexions.get(db, k) or {}).get("statut") == "connecte"
                                                          for k in connexions.PLATFORMS):
            print("Comptes connectés dans l'app ignorés : secret CONNEXIONS_KEY absent.", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001  (sans connexion lisible, les secrets GitHub restent valables)
        print(f"Connexions de l'app non lues : {exc}", file=sys.stderr)


def cmd_status(_args):
    print("Sources :")
    for cls in ALL_COLLECTORS:
        c = cls()
        state = "✓ configurée" if c.enabled() else "✗ manque " + ", ".join(c.missing_env())
        print(f"  {c.label:45s} {state}")
    print("\nSorties :")
    print("  Slack :", "✓" if os.environ.get("SLACK_WEBHOOK_URL") else "✗ (SLACK_WEBHOOK_URL)")
    print("  E-mail :", "✓" if os.environ.get("SMTP_HOST") else "✗ (SMTP_HOST, ALERT_EMAIL_TO...)")
    print("  Base :", "Postgres" if os.environ.get("DATABASE_URL", "").startswith("postgres") else "SQLite locale (data/tracking.db)")


def collect(db: DB, days: int, only: list[str] | None) -> list[str]:
    end = datetime.now(timezone.utc).date() - timedelta(days=1)  # hier : journée complète
    start = end - timedelta(days=days - 1)
    run_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    errors = []
    for cls in ALL_COLLECTORS:
        c = cls()
        if only and c.name not in only:
            continue
        if only and c.name == "geo":
            c.forced = True
        if not c.enabled():
            continue
        print(f"→ {c.label} ({start} → {end})", flush=True)
        try:
            res = c.collect(start, end)
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            with db.transaction():
                db.replace_metrics(c.name, [(m.day, c.name, m.channel, m.metric, m.value, now) for m in res.metrics])
                if res.accounts:
                    db.upsert_accounts(res.accounts, now)
                db.log_run(run_at, c.name, "ok", len(res.metrics) + len(res.accounts), " | ".join(res.warnings))
            print(f"   ✓ {len(res.metrics)} métriques, {len(res.accounts)} comptes" + (f" ({'; '.join(res.warnings)})" if res.warnings else ""))
        except Exception as exc:  # une source en panne ne bloque pas les autres
            db.conn.rollback()
            db.log_run(run_at, c.name, "erreur", 0, f"{type(exc).__name__}: {exc}")
            db.commit()
            errors.append(f"{c.label} : {exc}")
            print(f"   ✗ {exc}", file=sys.stderr)
    return errors


def cmd_collect(args):
    db = DB()
    use_connexions(db)
    collect(db, args.days, args.only.split(",") if args.only else None)


def make_pdf(snap, alerts, summary, demo=False, output=None):
    """Rapport PDF ; une erreur de rendu ne doit jamais bloquer la collecte ni les alertes."""
    try:
        from .report import build_pdf

        pdf = build_pdf(snap, alerts, summary, demo=demo, output=output)
        print(f"Rapport PDF : {pdf}")
        return pdf
    except Exception as exc:
        print(f"Rapport PDF non généré : {type(exc).__name__}: {exc}", file=sys.stderr)
        return None


def demo_snapshot():
    from .demo import DEMO_SUMMARY, seed

    path = ROOT / "data" / "demo.db"
    if path.exists():
        path.unlink()
    db = DB(f"sqlite:///{path}")
    as_of = seed(db)
    snap = kpis.compute(db, as_of)
    return snap, alerts_mod.evaluate(snap), DEMO_SUMMARY


def cmd_test_notify(_args):
    """Envoie un exemple complet (données fictives) : alertes mises en forme + rapport PDF."""
    snap, al, summary = demo_snapshot()
    pdf = make_pdf(snap, al, summary, demo=True, output=ROOT / "site" / "rapport-flugia-exemple.pdf")
    summary = "_Message de test avec des données fictives : il montre la mise en forme des alertes et du rapport._\n\n" + summary
    sent = notify.send_report(pdf, summary, snap, al)
    print("Message de test envoyé via : " + (", ".join(sent) if sent else "aucun canal configuré"))


def cmd_run(args):
    db = DB()
    use_connexions(db)
    cmd_status(args)
    print()
    collect(db, args.days, args.only.split(",") if args.only else None)
    try:  # veille Crunchbase : relevé de flugia.com, comparé au relevé précédent
        from .crunchbase import watch_site
        changes = watch_site(db)
        print(f"Veille du site : {len(changes)} changement(s) détecté(s)")
    except Exception as e:  # noqa: BLE001  (le site injoignable ne doit pas bloquer la collecte)
        db.conn.rollback()
        print(f"Veille du site indisponible : {e}")
    snap = kpis.compute(db)
    all_alerts = alerts_mod.evaluate(snap, objectives_mod.load(db), db)
    weekly = args.weekly or date.today().weekday() == 0
    # En semaine : seules les alertes urgentes sont diffusées (et une seule fois) ; le reste va dans le rapport du lundi.
    new_alerts = alerts_mod.only_new(db, alerts_mod.urgent(all_alerts))

    summary = None
    if weekly and os.environ.get("ANTHROPIC_API_KEY") and not args.no_ai:
        from .analyst import write_summary
        summary = write_summary(snap, all_alerts)

    dashboard.build(snap, all_alerts, summary)
    print(f"Tableau de bord : {dashboard.OUTPUT}")
    pdf = make_pdf(snap, all_alerts, summary)

    if args.no_notify:
        return
    if weekly:
        sent = notify.send_report(pdf, summary, snap, all_alerts)
    else:
        sent = notify.send_alerts(new_alerts, snap)
    print("Diffusion : " + (", ".join(sent) if sent else "rien à envoyer"))


def cmd_presse(args):
    """Veille de 18h : actualité IA et sujets pour la presse, fichier presse, veille X des grands comptes de l'IA."""
    db = DB()
    presse_alert = None
    try:  # relations presse : veille de l'actualité IA et sujets notés pour la presse belge
        from . import presse
        bilan = presse.run(db)
        presse_alert = presse.alert_text(bilan["sujets"], bilan["seuil"])
    except Exception as e:  # noqa: BLE001  (une étape en panne ne doit pas bloquer les suivantes)
        db.conn.rollback()
        print(f"Veille presse indisponible : {type(e).__name__}: {e}")
    try:  # fichier presse : journalistes qui écrivent sur l'IA
        from . import journalistes
        journalistes.run(db)
    except Exception as e:  # noqa: BLE001
        db.conn.rollback()
        print(f"Fichier presse indisponible : {type(e).__name__}: {e}")
    try:  # veille X : posts des grands comptes de l'IA
        from . import xwatch
        xwatch.run(db, os.environ.get("X_BEARER_TOKEN"))
    except Exception as e:  # noqa: BLE001
        db.conn.rollback()
        print(f"Veille X indisponible : {type(e).__name__}: {e}")
    if presse_alert and not args.no_notify:
        sent = notify.send("Relations presse : nouveaux sujets à saisir", presse_alert)
        print("Sujets presse : " + (", ".join(sent) if sent else "affichés dans la console"))


def cmd_video_agent(args):
    """Phase du réalisateur IA (Claude Code + skill video-shotcraft) : lancé par le workflow video-agent.yml."""
    from . import video, video_agent
    from .db import DB

    storage = video.Storage.from_secrets(os.environ.get)
    db = DB()
    try:
        agent = video_agent.run_phase(db, storage, args.id, args.phase)
    finally:
        db.close()
    print(f"Phase {args.phase} terminée · coût cumulé {agent.get('cout', 0):.2f} $")


def cmd_video_render(args):
    """Rend les vidéos en attente (ou --id) : lancé par le workflow video.yml."""
    from . import video
    from .db import DB

    storage = video.Storage.from_secrets(os.environ.get)
    db = DB()
    try:
        n = video.render_pending(db, storage, only=args.id or None)
    finally:
        db.close()
    print(f"{n} vidéo(s) rendue(s)")
    if args.id and n == 0:
        sys.exit(1)


def cmd_pubs(args):
    """Publicité : rapport du matin et propositions (« rapport »), ou application des actions validées (« appliquer »)."""
    from . import pubs

    keys = list(pubs.PLATFORMS) if args.plateforme == "toutes" else [args.plateforme]
    db = DB()
    use_connexions(db)
    try:
        pubs.init(db)
        for key in keys:
            mod = pubs.platform(key)
            client = mod.client_from_env()
            if client is None:
                print(f"{mod.LABEL} : accès non configuré, plateforme ignorée.")
                continue
            try:
                if args.mode == "verifier":
                    res = pubs.check_access(db, key, client)
                    print(f"{mod.LABEL} : écriture " + {True: "autorisée", False: "REFUSÉE", None: "non testée"}[res.get("ecriture")])
                    continue
                if args.mode in ("appliquer", "les deux"):
                    print(f"{mod.LABEL} : {pubs.apply_validated(db, key, client)} action(s) appliquée(s)")
                if args.mode in ("rapport", "les deux"):
                    _rid, analysis, synthese = pubs.run_report(db, key, client, ai=not args.no_ai,
                                                               audit=True if args.audit else None)
                    if not args.no_notify and (analysis["propositions"] or synthese):
                        url = os.environ.get("DASHBOARD_URL")
                        body = pubs.slack_text(key, analysis, synthese) + (f"\n{url.rstrip('/')}/publicite-{key}" if url else "")
                        sent = notify.send(f"Publicité · {mod.LABEL} : rapport du matin", body)
                        print("Rapport : " + (", ".join(sent) if sent else "affiché dans la console"))
            except Exception as e:  # noqa: BLE001  (une plateforme en panne n'empêche pas l'autre)
                db.conn.rollback()
                print(f"{mod.LABEL} indisponible : {type(e).__name__}: {e}")
    finally:
        db.close()


def cmd_dashboard(args):
    db = DB()
    snap = kpis.compute(db)
    dashboard.build(snap, alerts_mod.evaluate(snap, objectives_mod.load(db), db))
    print(f"Tableau de bord : {dashboard.OUTPUT}")


def cmd_demo(args):
    snap, al, summary = demo_snapshot()
    out = Path(args.output) if args.output else ROOT / "site" / "demo.html"
    dashboard.build(snap, al, summary, demo=True, output=out)
    print(f"{len(al)} alertes de démonstration\nTableau de bord de démonstration : {out}")
    if args.pdf:
        make_pdf(snap, al, summary, demo=True, output=out.with_name("rapport-demo.pdf"))


def main(argv=None):
    load_dotenv()
    p = argparse.ArgumentParser(prog="flugia_tracking", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status").set_defaults(func=cmd_status)
    for name, func in (("collect", cmd_collect), ("run", cmd_run)):
        sp = sub.add_parser(name)
        sp.add_argument("--days", type=int, default=7, help="nombre de jours à (re)collecter (90 pour un historique)")
        sp.add_argument("--only", help="liste de sources, ex. google_ads,meta")
        if name == "run":
            sp.add_argument("--weekly", action="store_true", help="forcer la synthèse hebdomadaire")
            sp.add_argument("--no-notify", action="store_true")
            sp.add_argument("--no-ai", action="store_true", help="ne pas appeler Claude pour la synthèse")
        sp.set_defaults(func=func)
    sp = sub.add_parser("presse")
    sp.add_argument("--no-notify", action="store_true")
    sp.set_defaults(func=cmd_presse)
    sub.add_parser("dashboard").set_defaults(func=cmd_dashboard)
    sp = sub.add_parser("video-agent", help="réalisateur IA : phase storyboard ou réalisation d'une vidéo sur mesure")
    sp.add_argument("--id", required=True, help="identifiant de la vidéo")
    sp.add_argument("--phase", required=True, choices=["storyboard", "realisation"])
    sp.set_defaults(func=cmd_video_agent)
    sp = sub.add_parser("video-render", help="rendre les vidéos en attente (Création vidéo)")
    sp.add_argument("--id", help="identifiant d'une vidéo précise")
    sp.set_defaults(func=cmd_video_render)
    sp = sub.add_parser("pubs", help="Publicité (Meta, Google Ads) : rapport du matin (méthode claude-ads) ou actions validées")
    sp.add_argument("mode", choices=["rapport", "appliquer", "les deux", "verifier"])
    sp.add_argument("--plateforme", default="toutes", choices=["toutes", "meta", "google"])
    sp.add_argument("--no-ai", action="store_true", help="ne pas faire rédiger le rapport par Claude")
    sp.add_argument("--audit", action="store_true", help="forcer l'audit complet du compte (sinon une fois par semaine)")
    sp.add_argument("--no-notify", action="store_true")
    sp.set_defaults(func=cmd_pubs)
    sub.add_parser("test-notify").set_defaults(func=cmd_test_notify)
    sp = sub.add_parser("demo")
    sp.add_argument("--output")
    sp.add_argument("--pdf", action="store_true", help="générer aussi le rapport PDF de démonstration")
    sp.set_defaults(func=cmd_demo)
    args = p.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
