import { get } from "@vercel/blob";
import { isAuthorized } from "@/lib/auth";
import { getEpisode } from "@/lib/db";

export const runtime = "nodejs";

async function readJson(url: string) {
  const result = await get(url, { access: "private" });
  if (!result?.stream) return [];
  return new Response(result.stream).json();
}

export async function GET(
  request: Request,
  { params }: { params: Promise<{ id: string }> },
) {
  if (!isAuthorized(request, "COMMUTECAST_ACCESS_TOKEN")) {
    return Response.json({ error: "Unauthorized" }, { status: 401 });
  }
  const { id } = await params;
  const episode = await getEpisode(Number(id));
  if (!episode) return Response.json({ error: "Not found" }, { status: 404 });
  try {
    const [transcript, chapters] = await Promise.all([
      readJson(String(episode.transcript_blob_url)),
      readJson(String(episode.chapters_blob_url)),
    ]);
    return Response.json({ transcript, chapters });
  } catch (error) {
    console.error("Episode content read failed", error);
    return Response.json({ error: "Episode content unavailable" }, { status: 503 });
  }
}
