// Liens suivis des automatisations DM : /functions/v1/r/<code>
// Enregistre le clic (un lien = une personne) puis redirige vers la page, avec les UTM pour GA4.
// Les aperçus de lien générés par Instagram, Facebook, LinkedIn… sont enregistrés comme « robot » (non comptés).
import { createClient } from "npm:@supabase/supabase-js@2";

const db = createClient(Deno.env.get("SUPABASE_URL")!, Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!, { auth: { persistSession: false } });
const ROBOTS = ["facebookexternalhit", "facebot", "instagram", "linkedinbot", "twitterbot", "whatsapp", "telegrambot", "slackbot",
  "discordbot", "googlebot", "bingbot", "applebot", "skypeuripreview", "embedly", "preview", "crawler", "spider", "bot/"];
const FALLBACK = Deno.env.get("DM_FALLBACK_URL") ?? "https://flugia.com";

function withUtm(target: string, source: string, campaign: string): string {
  try {
    const u = new URL(target);
    if (!/^https?:$/.test(u.protocol)) return target;
    for (const [k, v] of [["utm_source", source], ["utm_medium", "dm"], ["utm_campaign", campaign]]) {
      if (!u.searchParams.has(k)) u.searchParams.set(k, v);
    }
    return u.toString();
  } catch { return target; }
}
const slug = (t: string) => (t || "").toLowerCase().normalize("NFD").replace(/[̀-ͯ]/g, "").replace(/[^a-z0-9]+/g, "-")
  .replace(/^-|-$/g, "").slice(0, 60) || "automatisation";

Deno.serve(async (req) => {
  const code = new URL(req.url).pathname.split("/").filter(Boolean).pop() ?? "";
  const { data } = await db.from("ui_dm_liens").select("code, automation_id, contact_id, url, no").eq("code", code).limit(1);
  const link = data?.[0];
  if (!link) return Response.redirect(FALLBACK, 302);
  const agent = req.headers.get("user-agent") ?? "";
  const robot = !agent || ROBOTS.some((r) => agent.toLowerCase().includes(r));
  const { data: autos } = await db.from("ui_dm_automations").select("nom, reseau").eq("id", link.automation_id).limit(1);
  const { data: contacts } = await db.from("ui_dm_contacts").select("reseau").eq("id", link.contact_id).limit(1);
  const reseau = autos?.[0]?.reseau ?? contacts?.[0]?.reseau ?? "social";
  if (req.method !== "HEAD") {
    await db.from("ui_dm_clics").insert({
      id: crypto.randomUUID().replaceAll("-", ""), code, automation_id: link.automation_id, contact_id: link.contact_id,
      clique_le: new Date().toISOString().slice(0, 19) + "+00:00", robot: robot ? 1 : 0, no: link.no ?? 1, agent: agent.slice(0, 300),
      referent: (req.headers.get("referer") ?? "").slice(0, 300) || null,
    });
  }
  return new Response(null, { status: 302, headers: { Location: withUtm(link.url || FALLBACK, reseau, slug(autos?.[0]?.nom ?? "")), "Cache-Control": "no-store" } });
});
