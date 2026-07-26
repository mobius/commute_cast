export type TranscriptCue = {
  start: number;
  end?: number;
  text: string;
  speaker?: string;
};

export type Chapter = {
  start_seconds: number;
  title: string;
  summary: string;
};

export type PublishedEpisode = {
  source_id: number;
  podcast_title: string;
  title: string;
  description?: string;
  audio_url: string;
  image_url?: string;
  duration_seconds?: number;
  published_at?: string;
  score?: number;
  reason?: string;
  highlights?: string[];
  transcript: TranscriptCue[];
  chapters: Chapter[];
};

export type DailyPublish = {
  date: string;
  episodes: PublishedEpisode[];
};
