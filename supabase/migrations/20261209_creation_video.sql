-- Création vidéo (section « Création vidéo » du Pilotage) : vidéos, storyboards et fichiers.
-- Table lue/écrite par l'interface (utilisateur lecture_tableau) et par le rendu GitHub Actions (DATABASE_URL).
-- Fichiers (captures d'entrée et MP4 rendus) dans le bucket privé « videos », accessible avec la clé service uniquement ;
-- l'interface affiche les vidéos par des liens signés temporaires.

CREATE TABLE IF NOT EXISTS ui_videos (
  id TEXT PRIMARY KEY,
  cree_le TEXT NOT NULL,
  maj_le TEXT NOT NULL,
  cree_par TEXT,
  titre TEXT NOT NULL,
  format TEXT NOT NULL DEFAULT '16:9',
  brief TEXT,
  storyboard TEXT,
  statut TEXT NOT NULL DEFAULT 'brouillon',
  erreur TEXT,
  fichier TEXT,
  duree DOUBLE PRECISION,
  demande_le TEXT,
  rendu_le TEXT,
  mode TEXT NOT NULL DEFAULT 'studio',   -- 'studio' (scènes prêtes) ou 'sur_mesure' (réalisateur IA)
  agent TEXT                              -- JSON du réalisateur IA : plans, budget, storyboard proposé, retours, journal, coût
);

-- Idempotent si la table a été créée par une version précédente de cette migration
ALTER TABLE ui_videos ADD COLUMN IF NOT EXISTS mode TEXT NOT NULL DEFAULT 'studio';
ALTER TABLE ui_videos ADD COLUMN IF NOT EXISTS agent TEXT;

ALTER TABLE ui_videos ENABLE ROW LEVEL SECURITY;  -- aucune politique : pas d'accès par l'API publique

GRANT SELECT, INSERT, UPDATE, DELETE ON ui_videos TO service_role;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'lecture_tableau') THEN
    GRANT SELECT, INSERT, UPDATE, DELETE ON ui_videos TO lecture_tableau;
  END IF;
END $$;

-- Bucket privé : 100 Mo max par fichier, images, MP4 et projets sources (zip) des réalisations sur mesure
INSERT INTO storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
VALUES ('videos', 'videos', false, 104857600, ARRAY['image/png', 'image/jpeg', 'image/webp', 'video/mp4', 'application/zip'])
ON CONFLICT (id) DO UPDATE SET allowed_mime_types = EXCLUDED.allowed_mime_types;
