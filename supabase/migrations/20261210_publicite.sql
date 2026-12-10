-- Publicité (onglet « Publicité » du Pilotage : Meta, Google Ads…) : rapports du matin et actions proposées sur les comptes.
-- Méthode reprise de claude-ads (AgriciDaniel/claude-ads, MIT). Tables lues/écrites par l'interface (lecture_tableau)
-- et par le workflow publicite.yml (DATABASE_URL). Une action n'est appliquée sur la plateforme qu'après validation dans l'interface.

CREATE TABLE IF NOT EXISTS ui_pubs_rapports (
  id TEXT PRIMARY KEY,
  cree_le TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT 'meta',   -- plateforme : meta, google…
  donnees TEXT,      -- (« analyse » est un mot réservé de PostgreSQL) JSON : lignes (pubs, campagnes, mots-clés), décisions, contrôles d'audit, propositions
  synthese TEXT,     -- JSON : rapport rédigé par Claude (résumé, points, nouvelle série)
  erreur TEXT
);

CREATE TABLE IF NOT EXISTS ui_pubs_actions (
  id TEXT PRIMARY KEY,
  cree_le TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT 'meta',   -- plateforme : meta, google…
  rapport_id TEXT,
  type TEXT NOT NULL,              -- Meta : pause_ad, activate_ad, set_budget ; Google : pause_keyword, enable_keyword,
                                   -- set_campaign_budget, add_negative, remove_negative (retour arrière d'un négatif ajouté)
  cible_id TEXT NOT NULL,
  cible_nom TEXT,
  avant TEXT,                      -- JSON : état avant (sert au retour arrière et au contrôle avant écriture)
  apres TEXT,                      -- JSON : état demandé
  raison TEXT,                     -- JSON : justification et garde-fous
  statut TEXT NOT NULL DEFAULT 'proposee',  -- proposee, validee, appliquee, refusee, erreur, annulee
  decide_par TEXT,
  decide_le TEXT,
  applique_le TEXT,
  erreur TEXT,
  annule_action TEXT,              -- pour un retour arrière : identifiant de l'action annulée
  resultat TEXT                    -- JSON : réponse utile de la plateforme (ex. ressource du mot-clé négatif créé)
);

CREATE INDEX IF NOT EXISTS ui_pubs_actions_statut ON ui_pubs_actions (source, statut);

-- Atelier publicité (création, stratégie, pages d'arrivée, mesure) et audits complets hebdomadaires du catalogue claude-ads
CREATE TABLE IF NOT EXISTS ui_pubs_atelier (
  id TEXT PRIMARY KEY,
  cree_le TEXT NOT NULL,
  outil TEXT NOT NULL,             -- audit, marque, redaction, images, photoshoot, plan, budget, concurrents, lancement, test_ab,
                                   -- landing, attribution, suivi_serveur…
  source TEXT,                     -- plateforme (audit) ou groupe de l'atelier
  titre TEXT,
  entree TEXT,                     -- JSON : demande
  resultat TEXT,                   -- JSON : résultat
  fichiers TEXT,                   -- JSON : captures et images (chemins dans Supabase Storage, bucket des vidéos)
  auteur TEXT,
  erreur TEXT
);
CREATE INDEX IF NOT EXISTS ui_pubs_atelier_outil ON ui_pubs_atelier (outil, cree_le);

ALTER TABLE ui_pubs_rapports ENABLE ROW LEVEL SECURITY;  -- aucune politique : pas d'accès par l'API publique
ALTER TABLE ui_pubs_actions ENABLE ROW LEVEL SECURITY;
ALTER TABLE ui_pubs_atelier ENABLE ROW LEVEL SECURITY;

GRANT SELECT, INSERT, UPDATE, DELETE ON ui_pubs_rapports, ui_pubs_actions, ui_pubs_atelier TO service_role;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'lecture_tableau') THEN
    GRANT SELECT, INSERT, UPDATE, DELETE ON ui_pubs_rapports, ui_pubs_actions, ui_pubs_atelier TO lecture_tableau;
  END IF;
END $$;

-- L'utilisateur de l'interface (lecture_tableau) est soumis à la RLS : même politique que les autres tables ui_*
DO $$
DECLARE t TEXT;
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'lecture_tableau') THEN
    FOREACH t IN ARRAY ARRAY['ui_pubs_rapports', 'ui_pubs_actions', 'ui_pubs_atelier'] LOOP
      IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = t AND policyname = 'interface_ecriture') THEN
        EXECUTE format('CREATE POLICY interface_ecriture ON %I FOR ALL TO lecture_tableau USING (true) WITH CHECK (true)', t);
      END IF;
    END LOOP;
  END IF;
END $$;
