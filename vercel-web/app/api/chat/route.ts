import { get } from "@vercel/blob";
import { streamText } from "ai";
import { z } from "zod";
import { isAuthorized } from "@/lib/auth";
import { getEpisode } from "@/lib/db";
import { playbackModel } from "@/lib/providers";
import type { TranscriptCue } from "@/lib/types";

export const runtime = "nodejs";
export const maxDuration = 300;

const requestSchema = z.object({
  // Accept cached recommendation payloads created before episode IDs were
  // normalized at the API boundary.
  episodeId: z.coerce.number().int().positive(),
  positionSeconds: z.number().nonnegative().default(0),
  provider: z.enum(["minimax", "deepseek"]).optional(),
  question: z.string().min(1).max(4000),
});

async function transcriptContext(url: string, position: number) {
  const result = await get(url, { access: "private" });
  if (!result?.stream) return "";
  const cues = await new Response(result.stream).json() as TranscriptCue[];
  return cues
    .filter((cue) => Math.abs(cue.start - position) <= 180)
    .map((cue) => `[${Math.floor(cue.start / 60)}:${String(Math.floor(cue.start % 60)).padStart(2, "0")}] ${cue.speaker ? `${cue.speaker}: ` : ""}${cue.text}`)
    .join("\n")
    .slice(0, 30000);
}

export async function POST(request: Request) {
  if (!isAuthorized(request, "COMMUTECAST_ACCESS_TOKEN")) {
    return Response.json({ error: "Unauthorized" }, { status: 401 });
  }
  try {
    const input = requestSchema.parse(await request.json());
    const episode = await getEpisode(input.episodeId);
    if (!episode) return Response.json({ error: "Episode not found" }, { status: 404 });
    const nearby = await transcriptContext(
      String(episode.transcript_blob_url),
      input.positionSeconds,
    );
    const selected = playbackModel(input.provider);
    const result = streamText({
      model: selected.model,
      system: [
        "你是用户的播客共同收听者和思辨伙伴。使用自然、简洁的中文回答。",
        "只输出最终回答，不要输出思考过程、reasoning 或 <think> 标签。",
        "先直接回答，再说明节目内容依据，并在必要时指出反例或不确定性。",
        "不要声称知道未出现在提供内容里的信息。",
        `播客：${episode.podcast_title}`,
        `本期：${episode.title}`,
        `简介：${String(episode.description).slice(0, 5000)}`,
        `当前位置：${Math.floor(input.positionSeconds / 60)}:${String(Math.floor(input.positionSeconds % 60)).padStart(2, "0")}`,
        `附近字幕：\n${nearby || "没有可用字幕"}`,
      ].join("\n\n"),
      prompt: input.question,
      maxOutputTokens: 500,
    });
    return result.toTextStreamResponse({
      headers: { "X-CommuteCast-Provider": selected.name },
    });
  } catch (error) {
    console.error("Playback discussion failed", error);
    return Response.json(
      { error: error instanceof Error ? error.message : "Discussion failed" },
      { status: 400 },
    );
  }
}
