import { del, put } from "@vercel/blob";
import { z } from "zod";
import { isAuthorized } from "@/lib/auth";
import {
  clearDailyRecommendations,
  deleteDailyRecommendationsExcept,
  deleteEpisode,
  ensureSchema,
  listOrphanedEpisodes,
  replaceDailyRecommendation,
  upsertEpisode,
} from "@/lib/db";

export const runtime = "nodejs";

const cue = z.object({
  start: z.number().nonnegative(),
  end: z.number().nonnegative().optional(),
  text: z.string().min(1),
  speaker: z.string().optional(),
});

const chapter = z.object({
  start_seconds: z.number().nonnegative(),
  title: z.string().min(1),
  summary: z.string(),
});

const payloadSchema = z.object({
  date: z.iso.date(),
  episodes: z.array(z.object({
    source_id: z.number().int().positive(),
    podcast_title: z.string().min(1),
    title: z.string().min(1),
    description: z.string().default(""),
    audio_url: z.url(),
    image_url: z.string().default(""),
    duration_seconds: z.number().int().positive().optional(),
    published_at: z.string().optional(),
    score: z.number().min(0).max(1).default(.5),
    reason: z.string().default(""),
    highlights: z.array(z.string()).default([]),
    transcript: z.array(cue),
    chapters: z.array(chapter),
  })).max(30),
});

export async function POST(request: Request) {
  if (!isAuthorized(request, "UPLOAD_SECRET")) {
    return Response.json({ error: "Unauthorized" }, { status: 401 });
  }
  try {
    const payload = payloadSchema.parse(await request.json());
    await ensureSchema();
    const recommendations: Array<{
      episodeId: number;
      rank: number;
      score: number;
      reason: string;
      highlights: string[];
    }> = [];
    for (const [index, episode] of payload.episodes.entries()) {
      const prefix = `processed/${payload.date}/episode-${episode.source_id}`;
      const [transcript, chapters] = await Promise.all([
        put(`${prefix}/transcript.json`, JSON.stringify(episode.transcript), {
          access: "private",
          addRandomSuffix: false,
          contentType: "application/json",
          allowOverwrite: true,
        }),
        put(`${prefix}/chapters.json`, JSON.stringify(episode.chapters), {
          access: "private",
          addRandomSuffix: false,
          contentType: "application/json",
          allowOverwrite: true,
        }),
      ]);
      const episodeId = await upsertEpisode({
        sourceId: episode.source_id,
        podcastTitle: episode.podcast_title,
        title: episode.title,
        description: episode.description,
        audioUrl: episode.audio_url,
        imageUrl: episode.image_url,
        durationSeconds: episode.duration_seconds,
        publishedAt: episode.published_at,
        transcriptBlobUrl: transcript.url,
        chaptersBlobUrl: chapters.url,
      });
      recommendations.push({
        episodeId,
        rank: index + 1,
        score: episode.score,
        reason: episode.reason,
        highlights: episode.highlights,
      });
    }

    // Switch the daily list only after every blob and episode row is ready.
    await clearDailyRecommendations(payload.date);
    for (const recommendation of recommendations) {
      await replaceDailyRecommendation({ date: payload.date, ...recommendation });
    }

    // The new date is now live. Old recommendations can be removed safely.
    await deleteDailyRecommendationsExcept(payload.date);
    const orphaned = await listOrphanedEpisodes();
    let cleaned = 0;
    for (const episode of orphaned) {
      try {
        await del([
          String(episode.transcript_blob_url),
          String(episode.chapters_blob_url),
        ]);
        await deleteEpisode(Number(episode.id));
        cleaned += 1;
      } catch (cleanupError) {
        // Keep the DB row so a later publish can retry the Blob deletion.
        console.error("Deferred orphan cleanup", episode.id, cleanupError);
      }
    }
    return Response.json({
      date: payload.date,
      published: payload.episodes.length,
      cleaned,
      retentionDays: 1,
    });
  } catch (error) {
    console.error("Daily publish failed", error);
    return Response.json(
      { error: error instanceof Error ? error.message : "Publish failed" },
      { status: 400 },
    );
  }
}
