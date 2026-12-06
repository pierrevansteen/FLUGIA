// Relevé des commentaires des pages entreprise LinkedIn (appelé toutes les 10 minutes par pg_cron).
//
// Pour chaque automatisation LinkedIn active rattachée à une page connectée et cochée :
//  1. posts suivis : la publication indiquée, sinon les 10 derniers posts de la page ;
//  2. commentaires de ces posts contenant le mot-clé (personnes uniquement, une fois par automatisation) ;
//  3. la personne arrive dans « LinkedIn assisté » avec le message prêt et ses liens suivis (l'envoi reste manuel :
//     LinkedIn n'autorise pas une page à écrire en privé par API) ; réponse publique facultative au nom de la page.
// LinkedIn interdit de conserver les données de profil des membres : on garde l'URN et le lien du commentaire.
import { createClient } from "npm:@supabase/supabase-js@2";

const env = (k: string, d = "") => Deno.env.get(k) ?? d;
const LINK_BASE = `${env("SUPABASE_URL")}/functions/v1/r/`;
const db = createClient(env("SUPABASE_URL"), env("SUPABASE_SERVICE_ROLE_KEY"), { auth: { persistSession: false } });
const now = () => new Date().toISOString().slice(0, 19) + "+00:00";
const uid = () => crypto.randomUUID().replaceAll("-", "");
const json = (o: unknown, status = 200) => new Response(JSON.stringify(o), { status, headers: { "Content-Type": "application/json" } });

function version(): string {
  if (env("LINKEDIN_VERSION")) return env("LINKEDIN_VERSION");
  const d = new Date();
  d.setUTCMonth(d.getUTCMonth() - 2);
  return `${d.getUTCFullYear()}${String(d.getUTCMonth() + 1).padStart(2, "0")}`;
}
class Expired extends Error {}
async function li(method: string, path: string, token: string, body?: unknown) {
  const r = await fetch(`https://api.linkedin.com/rest${path}`, {
    method, body: body ? JSON.stringify(body) : undefined,
    headers: { Authorization: `Bearer ${token}`, "LinkedIn-Version": version(), "X-Restli-Protocol-Version": "2.0.0", "Content-Type": "application/json" },
  });
  if (r.status === 401) throw new Expired("Jeton LinkedIn expiré");
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j?.message ?? `LinkedIn HTTP ${r.status}`);
  return j;
}
const enc = encodeURIComponent;

// ------------------------------------------------------------ même logique que flugia_tracking/dm.py
function normalize(t: string): string {
  return (t || "").toLowerCase().normalize("NFD").replace(/[̀-ͯ]/g, "").replace(/[^a-z0-9]+/g, " ").trim().replace(/\s+/g, " ");
}
function keywordHit(comment: string, raw: string): string | null {
  const kws: string[] = [];
  for (const x of (raw || "").split(/[,;\n]/)) {
    const k = x.trim() === "*" ? "*" : normalize(x);
    if (k && !kws.includes(k)) kws.push(k);
  }
  if (kws.includes("*")) return "*";
  const text = ` ${normalize(comment)} `;
  return kws.find((k) => text.includes(` ${k} `)) ?? null;
}
const render = (tpl: string) => (tpl || "").replaceAll("{prenom}", "").replaceAll("{username}", "")
  .replace(/[ \t]{2,}/g, " ").replace(/[ \t]+([,.!])/g, "$1").trim();
function postUrn(pub: string): string | null {
  const m = (pub || "").match(/urn:li:(activity|share|ugcPost):(\d+)/) ?? (pub || "").match(/(activity|share|ugcPost)[-:](\d{10,})/);
  return m ? `urn:li:${m[1]}:${m[2]}` : null;
}
async function log(type: string, autoId: string | null, contactId: string | null, detail = "") {
  await db.from("ui_dm_evenements").insert({ id: uid(), le: now(), automation_id: autoId, contact_id: contactId, type, detail: detail.slice(0, 500) });
}

// Jeton valable (renouvelé s'il expire dans moins de 3 jours et qu'un jeton de renouvellement existe).
async function token(c: Record<string, any>): Promise<string> {
  const exp = c.token_expire ? Date.parse(c.token_expire) : 0;
  if (exp && exp - Date.now() < 3 * 86400_000 && c.refresh_token && env("LINKEDIN_CLIENT_ID")) {
    const r = await fetch("https://www.linkedin.com/oauth/v2/accessToken", {
      method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({ grant_type: "refresh_token", refresh_token: c.refresh_token, client_id: env("LINKEDIN_CLIENT_ID"),
        client_secret: env("LINKEDIN_CLIENT_SECRET") }),
    });
    const t = await r.json().catch(() => ({}));
    if (r.ok && t.access_token) {
      const expire = new Date(Date.now() + Number(t.expires_in ?? 5184000) * 1000).toISOString().slice(0, 19) + "+00:00";
      await db.from("ui_dm_comptes").update({ page_token: t.access_token, refresh_token: t.refresh_token ?? c.refresh_token, token_expire: expire, statut: "ok" }).eq("id", c.id);
      return t.access_token;
    }
  }
  if (exp && exp < Date.now()) throw new Expired("Jeton LinkedIn expiré");
  return c.page_token;
}

async function runAutomation(a: Record<string, any>, c: Record<string, any>, tok: string) {
  const since = Math.max(Date.parse(a.cree_le ?? "") || 0, Date.now() - 14 * 86400_000);
  const posts: string[] = [];
  const fixed = postUrn(a.publication ?? "");
  if (fixed) posts.push(fixed);
  else {
    const r = await li("GET", `/posts?author=${enc(c.org_urn)}&q=author&count=10&sortBy=LAST_MODIFIED`, tok);
    for (const p of r.elements ?? []) if (p.id) posts.push(p.id);
  }
  let nouveaux = 0;
  for (const post of posts) {
    const r = await li("GET", `/socialActions/${enc(post)}/comments?count=100`, tok);
    for (const cm of r.elements ?? []) {
      const actor: string = cm.actor ?? "";
      const created = Number(cm.created?.time ?? 0);
      const text: string = cm.message?.text ?? "";
      const curn: string = cm.commentUrn ?? cm["$URN"] ?? "";
      if (!actor.startsWith("urn:li:person:") || created < since || !curn) continue;
      const hit = keywordHit(text, a.mots_cles);
      if (!hit) continue;
      const cid = `${a.id}:${actor}`;
      const url = `https://www.linkedin.com/feed/update/${post}?commentUrn=${enc(curn)}`;
      const ins = await db.from("ui_dm_contacts").insert({
        id: cid, automation_id: a.id, reseau: "linkedin", user_id: actor, nom: null, profil_url: url, commentaire: text.slice(0, 500),
        comment_id: curn, statut: "a_envoyer", relances: 0, cree_le: now(), maj_le: now(),
      });
      if (ins.error) continue; // déjà relevé pour cette automatisation
      nouveaux++;
      // Liens du message (1 ou 2), suivis ou non
      const lines: string[] = [];
      let first: string | null = null;
      for (const [no, u, t] of [[1, "lien", "lien_suivi"], [2, "lien2", "lien2_suivi"]] as const) {
        const dest = (a[u] || "").trim();
        if (!dest) continue;
        if (a[t] === null || a[t] === undefined || Number(a[t]) === 1) {
          const code = uid().slice(0, 8);
          await db.from("ui_dm_liens").insert({ code, automation_id: a.id, contact_id: cid, url: dest, no, cree_le: now() });
          lines.push(LINK_BASE + code);
          first ??= code;
        } else lines.push(dest);
      }
      await db.from("ui_dm_contacts").update({ message: [render(a.message), ...lines].join("\n"), lien_code: first }).eq("id", cid);
      await log("commentaire", a.id, cid, `LinkedIn, mot-clé « ${hit} » : ${text}`);
      const opts = (a.reponse_publique || "").split("\n").map((s: string) => s.trim()).filter(Boolean);
      if (opts.length) {
        const reply = opts[Math.floor(Math.random() * opts.length)];
        try {
          await li("POST", `/socialActions/${enc(curn)}/comments`, tok,
            { actor: c.org_urn, object: post, parentComment: curn, message: { text: reply } });
          await log("reponse_publique", a.id, cid, reply);
        } catch (e) { await log("erreur", a.id, cid, `réponse publique LinkedIn : ${(e as Error).message}`); }
      }
    }
  }
  return nouveaux;
}

Deno.serve(async (req) => {
  const force = new URL(req.url).searchParams.get("force") === "1";
  // Pas plus d'un relevé toutes les 3 minutes (la fonction est appelable sans jeton par le planificateur).
  const { data: last } = await db.from("ui_dm_evenements").select("le").eq("type", "releve_linkedin").order("le", { ascending: false }).limit(1);
  if (!force && last?.[0] && Date.now() - Date.parse(last[0].le) < 3 * 60_000) return json({ skipped: true });
  await log("releve_linkedin", null, null);
  const { data: autos } = await db.from("ui_dm_automations").select("*").eq("reseau", "linkedin").eq("actif", 1);
  const { data: comptes } = await db.from("ui_dm_comptes").select("*").eq("reseau", "linkedin").eq("actif", 1);
  const byId = new Map((comptes ?? []).map((c) => [c.id, c]));
  const res: Record<string, number | string> = {};
  for (const a of autos ?? []) {
    const c = byId.get(a.compte_id);
    if (!c) continue; // automatisation LinkedIn manuelle (sans page connectée) ou page non cochée
    try {
      res[a.id] = await runAutomation(a, c, await token(c));
    } catch (e) {
      res[a.id] = (e as Error).message;
      if (e instanceof Expired) await db.from("ui_dm_comptes").update({ statut: "Jeton LinkedIn expiré : reconnectez la page" }).eq("id", c.id);
      await log("erreur", a.id, null, `relevé LinkedIn : ${(e as Error).message}`);
    }
  }
  return json({ ok: true, automatisations: res });
});
