// Automatisations DM (façon ManyChat) pour Instagram et Facebook — réception des webhooks Meta.
//
// 1. Meta envoie ici chaque nouveau commentaire (Instagram : champ « comments » ; Facebook : champ « feed »).
// 2. Si une automatisation active correspond (publication + mot-clé), on répond en public (facultatif) puis on envoie
//    une réponse privée au commentaire (DM) :
//      - sans condition : le message et le lien suivi ;
//      - « abonnement exigé » (Instagram) : si la personne suit déjà le compte, le message final part tout de suite ;
//        sinon, un message avec deux boutons (« S'abonner » ouvre le profil, « C'est fait » confirme). À la confirmation,
//        on vérifie is_user_follow_business : abonnée → message final ; pas encore → relance avec les mêmes boutons.
// 3. Tout est enregistré dans les tables ui_dm_* lues par le Pilotage (rapport).
//
// Plusieurs Pages : chaque Page Facebook (et son compte Instagram) est connectée depuis le Pilotage
// (Automatisations › Comptes connectés, fonction meta-connect) et enregistrée dans ui_dm_comptes avec son jeton.
// Le webhook retrouve la Page grâce à l'identifiant reçu de Meta (entry.id) ; chaque automatisation peut viser un compte.
//
// Secrets (Supabase › Edge Functions › Secrets) :
//   META_APP_SECRET    clé secrète de l'app Meta (vérifie que les appels viennent bien de Meta)
//   META_VERIFY_TOKEN  facultatif : mot recopié dans la configuration du webhook chez Meta (par défaut « flugia-automatisations »)
//   META_PAGE_TOKEN / META_PAGE_ID / META_IG_ID : facultatifs, une Page de secours si aucune n'est connectée
//   GRAPH_VERSION      facultatif, ex. v23.0
// SUPABASE_URL et SUPABASE_SERVICE_ROLE_KEY sont fournis automatiquement par Supabase.
import { createClient } from "npm:@supabase/supabase-js@2";

const env = (k: string, d = "") => Deno.env.get(k) ?? d;
const GRAPH = `https://graph.facebook.com/${env("GRAPH_VERSION", "v23.0")}`;
const VERIFY = env("META_VERIFY_TOKEN", "flugia-automatisations");
type Acct = { id: string; page_id: string; ig_id: string; ig_username: string; token: string };
const FALLBACK: Acct = { id: "", page_id: env("META_PAGE_ID"), ig_id: env("META_IG_ID"), ig_username: env("META_IG_USERNAME"), token: env("META_PAGE_TOKEN") };
let ACCT: Acct = FALLBACK; // compte de l'événement en cours de traitement
const LINK_BASE = `${env("SUPABASE_URL")}/functions/v1/r/`;
const db = createClient(env("SUPABASE_URL"), env("SUPABASE_SERVICE_ROLE_KEY"), { auth: { persistSession: false } });

type Auto = Record<string, any>;
const now = () => new Date().toISOString().slice(0, 19) + "+00:00";
const uid = () => crypto.randomUUID().replaceAll("-", "");

// ------------------------------------------------------------ déclenchement (même logique que flugia_tracking/dm.py)
export function normalize(t: string): string {
  return (t || "").toLowerCase().normalize("NFD").replace(/[̀-ͯ]/g, "").replace(/[^a-z0-9]+/g, " ").trim().replace(/\s+/g, " ");
}
export function keywordHit(comment: string, raw: string): string | null {
  const kws: string[] = [];
  for (const x of (raw || "").split(/[,;\n]/)) {
    const k = x.trim() === "*" ? "*" : normalize(x);
    if (k && !kws.includes(k)) kws.push(k);
  }
  if (kws.includes("*")) return "*";
  const text = ` ${normalize(comment)} `;
  return kws.find((k) => text.includes(` ${k} `)) ?? null;
}
const permalinks = new Map<string, string>();
async function permalink(mediaId: string): Promise<string> {
  if (!permalinks.has(mediaId)) {
    const r = await graph("GET", `/${mediaId}?fields=permalink`);
    permalinks.set(mediaId, r?.permalink ?? "");
  }
  return permalinks.get(mediaId)!;
}
async function postMatches(pub: string, postId: string): Promise<boolean> {
  pub = (pub || "").trim();
  if (!pub) return true;
  if (pub === postId || postId.endsWith("_" + pub) || (postId.includes("_") && pub === postId.split("_")[1])) return true;
  const m = pub.match(/instagram\.com\/(?:[^/]+\/)?(?:p|reel|reels|tv)\/([A-Za-z0-9_-]+)/);
  if (m && postId) {
    const m2 = (await permalink(postId)).match(/\/(?:p|reel|reels|tv)\/([A-Za-z0-9_-]+)/);
    return !!m2 && m2[1] === m[1];
  }
  if (pub.includes("facebook.com") && postId) return pub.includes(postId.split("_").pop()!);
  return false;
}
const firstName = (nom?: string, username?: string) => (nom || "").trim().split(/\s+/)[0] || (username || "").replace(/^@/, "");
function render(tpl: string, nom?: string, username?: string): string {
  return (tpl || "").replaceAll("{prenom}", firstName(nom, username)).replaceAll("{username}", (username || "").replace(/^@/, ""))
    .replace(/[ \t]{2,}/g, " ").replace(/[ \t]+([,.])/g, "$1").trim();
}

// ------------------------------------------------------------ API Graph
async function graph(method: string, path: string, body?: unknown): Promise<any> {
  const sep = path.includes("?") ? "&" : "?";
  const r = await fetch(`${GRAPH}${path}${sep}access_token=${encodeURIComponent(ACCT.token)}`, {
    method, headers: { "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined,
  });
  const j = await r.json().catch(() => ({}));
  if (!r.ok || j.error) throw new Error(j?.error?.message ?? `HTTP ${r.status}`);
  return j;
}
const send = (recipient: Record<string, string>, message: unknown) =>
  graph("POST", `/${ACCT.page_id || "me"}/messages`, { recipient, message, messaging_type: "RESPONSE" });

// Message avec un bouton par lien (2 au plus) ; repli en texte simple si le modèle à boutons est refusé.
type Btn = { title: string; url: string };
async function sendLinks(recipient: Record<string, string>, text: string, btns: Btn[]) {
  try {
    await send(recipient, { attachment: { type: "template", payload: { template_type: "button", text: text.slice(0, 640),
      buttons: btns.slice(0, 3).map((b) => ({ type: "web_url", url: b.url, title: (b.title || "Ouvrir le lien").slice(0, 20) })) } } });
  } catch (_e) {
    await send(recipient, { text: `${text}\n\n${btns.map((b) => (btns.length > 1 ? `${b.title} : ` : "") + b.url).join("\n")}` });
  }
}
// Demande d'abonnement : bouton « S'abonner » (ouvre le profil Instagram) + bouton « C'est fait » (confirmation).
// Replis : réponse rapide avec le lien du profil dans le texte, puis texte simple (« réponds OK »).
async function sendFollowAsk(recipient: Record<string, string>, text: string, a: Auto) {
  const profile = ACCT.ig_username ? `https://www.instagram.com/${ACCT.ig_username}/` : "https://www.instagram.com/";
  const done = (a.bouton_abonnement || "C'est fait").slice(0, 20);
  const follow = (a.bouton_suivre || "S'abonner").slice(0, 20);
  try {
    await send(recipient, { attachment: { type: "template", payload: { template_type: "button", text: text.slice(0, 640), buttons: [
      { type: "web_url", url: profile, title: follow },
      { type: "postback", title: done, payload: `FOLLOW:${a.id}` },
    ] } } });
  } catch (_e) {
    try {
      await send(recipient, { text: `${text}\n\n👉 ${profile}`, quick_replies: [{ content_type: "text", title: done, payload: `FOLLOW:${a.id}` }] });
    } catch (_e2) {
      await send(recipient, { text: `${text}\n\n👉 ${profile}\nRéponds « OK » à ce message quand c'est fait.` });
    }
  }
}
// Abonnement au compte (null si Meta ne permet pas encore de le savoir, par ex. avant tout échange en message privé).
async function isFollower(userId: string): Promise<{ follows: boolean | null; name?: string; username?: string }> {
  try {
    const p = await graph("GET", `/${userId}?fields=is_user_follow_business,username,name`);
    return { follows: typeof p.is_user_follow_business === "boolean" ? p.is_user_follow_business : null, name: p.name, username: p.username };
  } catch (_e) {
    return { follows: null };
  }
}
const NON_ABONNE = "Je ne vois pas encore ton abonnement 🙈 Abonne-toi avec le bouton ci-dessous, puis appuie à nouveau sur « C'est fait » pour recevoir le lien.";

// ------------------------------------------------------------ base
async function log(type: string, autoId: string | null, contactId: string | null, detail = "") {
  await db.from("ui_dm_evenements").insert({ id: uid(), le: now(), automation_id: autoId, contact_id: contactId, type, detail: detail.slice(0, 500) });
}
// Liens du message (1 ou 2). Lien suivi : adresse unique à la personne (clics comptés) ; sinon adresse d'origine.
async function personLinks(a: Auto, contactId: string): Promise<{ btns: Btn[]; code: string | null }> {
  const btns: Btn[] = [];
  let first: string | null = null;
  for (const [no, b, u, t] of [[1, "bouton", "lien", "lien_suivi"], [2, "bouton2", "lien2", "lien2_suivi"]] as const) {
    const url = (a[u] || "").trim();
    if (!url) continue;
    const tracked = a[t] === null || a[t] === undefined || Number(a[t]) === 1;
    let sent = url;
    if (tracked) {
      const code = uid().slice(0, 8);
      await db.from("ui_dm_liens").insert({ code, automation_id: a.id, contact_id: contactId, url, no, cree_le: now() });
      sent = LINK_BASE + code;
      first ??= code;
    }
    btns.push({ title: (a[b] || "").trim() || "Ouvrir le lien", url: sent });
  }
  return { btns, code: first };
}
const setContact = (id: string, fields: Record<string, unknown>) => db.from("ui_dm_contacts").update({ ...fields, maj_le: now() }).eq("id", id);

// ------------------------------------------------------------ un commentaire
type Comment = { reseau: "instagram" | "facebook"; commentId: string; text: string; userId: string; username?: string; nom?: string; postId: string };

async function onComment(c: Comment) {
  const { data: autos } = await db.from("ui_dm_automations").select("*").eq("reseau", c.reseau).eq("actif", 1);
  for (const a of autos ?? []) {
    if (a.compte_id && a.compte_id !== ACCT.id) continue; // automatisation réservée à une autre Page
    const hit = keywordHit(c.text, a.mots_cles);
    if (!hit || !(await postMatches(a.publication, c.postId))) continue;
    const cid = `${a.id}:${c.userId}`;
    const ins = await db.from("ui_dm_contacts").insert({
      id: cid, automation_id: a.id, reseau: c.reseau, user_id: c.userId, username: c.username ?? null, nom: c.nom ?? null,
      commentaire: c.text.slice(0, 500), comment_id: c.commentId, statut: "en_cours", relances: 0, cree_le: now(), maj_le: now(),
    });
    if (ins.error) { await log("deja_traite", a.id, cid, c.text); continue; } // déjà touché(e) par cette automatisation
    await log("commentaire", a.id, cid, `mot-clé « ${hit} » : ${c.text}`);
    try {
      const opts = (a.reponse_publique || "").split("\n").map((s: string) => s.trim()).filter(Boolean);
      if (opts.length) {
        const reply = render(opts[Math.floor(Math.random() * opts.length)], c.nom, c.username);
        try {
          await graph("POST", c.reseau === "instagram" ? `/${c.commentId}/replies` : `/${c.commentId}/comments`, { message: reply });
          await log("reponse_publique", a.id, cid, reply);
        } catch (e) { await log("erreur", a.id, cid, `réponse publique : ${(e as Error).message}`); }
      }
      const to = { comment_id: c.commentId };
      const deja = a.reseau === "instagram" && Number(a.exiger_abonnement) === 1 ? (await isFollower(c.userId)).follows : null;
      if (a.reseau === "instagram" && Number(a.exiger_abonnement) === 1 && deja !== true) {
        await sendFollowAsk(to, render(a.message_abonnement, c.nom, c.username), a);
        await setContact(cid, { statut: "attente_abonnement" });
        await log("demande_abonnement", a.id, cid, deja === false ? "pas abonnée" : "abonnement non vérifiable avant échange");
      } else {
        if (deja === true) await log("abonnement_deja", a.id, cid);
        const { btns, code } = await personLinks(a, cid);
        await sendLinks(to, render(a.message, c.nom, c.username), btns);
        await setContact(cid, { statut: "lien_envoye", lien_code: code, envoye_le: now() });
        await log("lien_envoye", a.id, cid, btns.map((b) => b.url).join(" "));
      }
    } catch (e) {
      await setContact(cid, { statut: "erreur", erreur: (e as Error).message.slice(0, 300) });
      await log("erreur", a.id, cid, (e as Error).message);
    }
  }
}

// ------------------------------------------------------------ une réponse en DM (bouton « c'est fait » ou texte)
async function onMessage(reseau: string, userId: string, payload: string | null) {
  let q = db.from("ui_dm_contacts").select("*").eq("reseau", reseau).eq("user_id", userId).eq("statut", "attente_abonnement")
    .order("cree_le", { ascending: false }).limit(1);
  if (payload?.startsWith("FOLLOW:")) q = q.eq("automation_id", payload.slice(7));
  const { data } = await q;
  const contact = data?.[0];
  if (!contact) return;
  const { data: autos } = await db.from("ui_dm_automations").select("*").eq("id", contact.automation_id).limit(1);
  const a = autos?.[0];
  if (!a) return;
  const to = { id: userId };
  try {
    const p = await graph("GET", `/${userId}?fields=is_user_follow_business,username,name`);
    if (p.is_user_follow_business === true) {
      const { btns, code } = await personLinks(a, contact.id);
      await sendLinks(to, render(a.message, p.name ?? contact.nom, p.username ?? contact.username), btns);
      await setContact(contact.id, { statut: "lien_envoye", lien_code: code, envoye_le: now(), username: p.username ?? contact.username });
      await log("abonnement_confirme", a.id, contact.id);
      await log("lien_envoye", a.id, contact.id, btns.map((b) => b.url).join(" "));
    } else {
      const relances = Number(contact.relances || 0) + 1;
      await sendFollowAsk(to, render(a.message_non_abonne || NON_ABONNE, p.name ?? contact.nom, p.username ?? contact.username), a);
      await setContact(contact.id, { relances });
      await log("abonnement_absent", a.id, contact.id, `relance ${relances}`);
    }
  } catch (e) {
    await log("erreur", a.id, contact.id, `vérification de l'abonnement : ${(e as Error).message}`);
  }
}

// ------------------------------------------------------------ sécurité : signature Meta
async function validSignature(raw: string, header: string | null): Promise<boolean> {
  const secret = env("META_APP_SECRET");
  if (!secret || !header?.startsWith("sha256=")) return false;
  const key = await crypto.subtle.importKey("raw", new TextEncoder().encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const sig = new Uint8Array(await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(raw)));
  const hex = [...sig].map((b) => b.toString(16).padStart(2, "0")).join("");
  const given = header.slice(7);
  if (given.length !== hex.length) return false;
  let diff = 0;
  for (let i = 0; i < hex.length; i++) diff |= hex.charCodeAt(i) ^ given.charCodeAt(i);
  return diff === 0;
}

// ------------------------------------------------------------ compte de l'événement
async function accountFor(entryId: string): Promise<Acct | null> {
  if (!/^\d+$/.test(entryId)) return null;
  const { data } = await db.from("ui_dm_comptes").select("id, page_id, ig_id, ig_username, page_token, actif")
    .or(`page_id.eq.${entryId},ig_id.eq.${entryId}`).limit(1);
  const c = data?.[0];
  if (c) return Number(c.actif) === 1 ? { id: c.id, page_id: c.page_id, ig_id: c.ig_id ?? "", ig_username: c.ig_username ?? "", token: c.page_token } : null;
  if (FALLBACK.token && (entryId === FALLBACK.page_id || entryId === FALLBACK.ig_id)) return FALLBACK;
  return null;
}

// ------------------------------------------------------------ point d'entrée
Deno.serve(async (req) => {
  const url = new URL(req.url);
  if (req.method === "GET") { // vérification du webhook par Meta
    const ok = url.searchParams.get("hub.mode") === "subscribe" && url.searchParams.get("hub.verify_token") === VERIFY;
    return new Response(ok ? url.searchParams.get("hub.challenge") ?? "" : "Forbidden", { status: ok ? 200 : 403 });
  }
  const raw = await req.text();
  if (!(await validSignature(raw, req.headers.get("x-hub-signature-256")))) return new Response("Bad signature", { status: 401 });
  let body: any;
  try { body = JSON.parse(raw); } catch { return new Response("ok"); }
  const reseau = body.object === "instagram" ? "instagram" : body.object === "page" ? "facebook" : null;
  if (!reseau) return new Response("ok");
  // Un événement à la fois : le compte en cours (ACCT) est partagé par les appels à l'API Graph.
  const run = queue.then(() => handle(reseau, body));
  queue = run.catch(() => {});
  await run.catch((e) => log("erreur", null, null, `webhook : ${(e as Error).message}`));
  return new Response("ok"); // toujours 200, sinon Meta renvoie le même événement en boucle
});

let queue: Promise<unknown> = Promise.resolve();
async function handle(reseau: "instagram" | "facebook", body: any) {
  for (const entry of body.entry ?? []) {
    const acct = await accountFor(String(entry.id ?? ""));
    if (!acct) { await log("compte_inconnu", null, null, `${reseau} ${entry.id} : Page non connectée ou en pause`); continue; }
    ACCT = acct;
    for (const ch of entry.changes ?? []) {
      const v = ch.value ?? {};
      try {
        if (reseau === "instagram" && ch.field === "comments" && v.from?.id && v.from.id !== acct.ig_id && v.from.id !== entry.id) {
          await onComment({ reseau, commentId: v.id, text: v.text ?? "", userId: v.from.id, username: v.from.username, postId: v.media?.id ?? "" });
        } else if (reseau === "facebook" && ch.field === "feed" && v.item === "comment" && v.verb === "add" && v.from?.id && v.from.id !== acct.page_id && v.from.id !== entry.id) {
          await onComment({ reseau, commentId: v.comment_id, text: v.message ?? "", userId: v.from.id, nom: v.from.name, postId: v.post_id ?? "" });
        }
      } catch (e) { await log("erreur", null, null, `webhook : ${(e as Error).message}`); }
    }
    for (const m of entry.messaging ?? []) {
      if (m.message?.is_echo || !m.sender?.id) continue;
      const payload = m.message?.quick_reply?.payload ?? m.postback?.payload ?? null;
      try { await onMessage(reseau, m.sender.id, payload); } catch (e) { await log("erreur", null, null, `message : ${(e as Error).message}`); }
    }
  }
}
