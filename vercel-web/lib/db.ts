import { neon } from "@neondatabase/serverless";

function sql() {
  const url = process.env.DATABASE_URL;
  if (!url) throw new Error("DATABASE_URL is not configured");
  return neon(url);
}

export async function ensureSchema() {
  const db = sql();
  await db`
    CREATE TABLE IF NOT EXISTS commute_cast_episodes (
      id BIGSERIAL PRIMARY KEY,
      source_id BIGINT NOT NULL UNIQUE,
      podcast_title TEXT NOT NULL,
      title TEXT NOT NULL,
      description TEXT NOT NULL DEFAULT '',
      audio_url TEXT NOT NULL,
      image_url TEXT NOT NULL DEFAULT '',
      duration_seconds INTEGER,
      published_at TIMESTAMPTZ,
      transcript_blob_url TEXT NOT NULL,
      chapters_blob_url TEXT NOT NULL,
      processed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )
  `;
  await db`
    CREATE TABLE IF NOT EXISTS commute_cast_daily (
      recommendation_date DATE NOT NULL,
      episode_id BIGINT NOT NULL REFERENCES commute_cast_episodes(id) ON DELETE CASCADE,
      rank INTEGER NOT NULL,
      score DOUBLE PRECISION NOT NULL DEFAULT .5,
      reason TEXT NOT NULL DEFAULT '',
      highlights JSONB NOT NULL DEFAULT '[]'::jsonb,
      PRIMARY KEY (recommendation_date, episode_id)
    )
  `;
}

export async function upsertEpisode(input: {
  sourceId: number;
  podcastTitle: string;
  title: string;
  description: string;
  audioUrl: string;
  imageUrl: string;
  durationSeconds?: number;
  publishedAt?: string;
  transcriptBlobUrl: string;
  chaptersBlobUrl: string;
}) {
  const db = sql();
  const rows = await db`
    INSERT INTO commute_cast_episodes (
      source_id, podcast_title, title, description, audio_url, image_url,
      duration_seconds, published_at, transcript_blob_url, chapters_blob_url, processed_at
    ) VALUES (
      ${input.sourceId}, ${input.podcastTitle}, ${input.title}, ${input.description},
      ${input.audioUrl}, ${input.imageUrl}, ${input.durationSeconds ?? null},
      ${input.publishedAt ?? null}, ${input.transcriptBlobUrl}, ${input.chaptersBlobUrl}, NOW()
    )
    ON CONFLICT (source_id) DO UPDATE SET
      podcast_title = EXCLUDED.podcast_title,
      title = EXCLUDED.title,
      description = EXCLUDED.description,
      audio_url = EXCLUDED.audio_url,
      image_url = EXCLUDED.image_url,
      duration_seconds = EXCLUDED.duration_seconds,
      published_at = EXCLUDED.published_at,
      transcript_blob_url = EXCLUDED.transcript_blob_url,
      chapters_blob_url = EXCLUDED.chapters_blob_url,
      processed_at = NOW()
    RETURNING id
  `;
  return Number(rows[0].id);
}

export async function replaceDailyRecommendation(input: {
  date: string;
  episodeId: number;
  rank: number;
  score: number;
  reason: string;
  highlights: string[];
}) {
  const db = sql();
  await db`
    INSERT INTO commute_cast_daily (
      recommendation_date, episode_id, rank, score, reason, highlights
    ) VALUES (
      ${input.date}, ${input.episodeId}, ${input.rank}, ${input.score},
      ${input.reason}, ${JSON.stringify(input.highlights)}::jsonb
    )
    ON CONFLICT (recommendation_date, episode_id) DO UPDATE SET
      rank = EXCLUDED.rank,
      score = EXCLUDED.score,
      reason = EXCLUDED.reason,
      highlights = EXCLUDED.highlights
  `;
}

export async function clearDailyRecommendations(date: string) {
  const db = sql();
  await db`DELETE FROM commute_cast_daily WHERE recommendation_date = ${date}`;
}

export async function deleteDailyRecommendationsExcept(date: string) {
  const db = sql();
  await db`DELETE FROM commute_cast_daily WHERE recommendation_date <> ${date}`;
}

export async function listOrphanedEpisodes() {
  const db = sql();
  return db`
    SELECT e.id, e.transcript_blob_url, e.chapters_blob_url
    FROM commute_cast_episodes e
    WHERE NOT EXISTS (
      SELECT 1 FROM commute_cast_daily d WHERE d.episode_id = e.id
    )
  `;
}

export async function deleteEpisode(id: number) {
  const db = sql();
  await db`DELETE FROM commute_cast_episodes WHERE id = ${id}`;
}

export async function listLatestEpisodes() {
  const db = sql();
  return db`
    SELECT d.recommendation_date, d.rank, d.score, d.reason, d.highlights,
           e.id, e.source_id, e.podcast_title, e.title, e.description, e.audio_url,
           e.image_url, e.duration_seconds, e.published_at
    FROM commute_cast_daily d
    JOIN commute_cast_episodes e ON e.id = d.episode_id
    WHERE d.recommendation_date = (SELECT MAX(recommendation_date) FROM commute_cast_daily)
    ORDER BY d.rank
  `;
}

export async function getEpisode(id: number) {
  const db = sql();
  const rows = await db`
    SELECT * FROM commute_cast_episodes WHERE id = ${id} LIMIT 1
  `;
  return rows[0] ?? null;
}
