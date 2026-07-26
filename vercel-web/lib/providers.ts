import { createOpenAICompatible } from "@ai-sdk/openai-compatible";

const definitions = {
  minimax: {
    baseURL: process.env.MINIMAX_BASE_URL ?? "https://api.minimaxi.com/v1",
    apiKey: process.env.MINIMAX_API_KEY,
    model: process.env.MINIMAX_MODEL ?? "MiniMax-M2.7-highspeed",
  },
  deepseek: {
    baseURL: process.env.DEEPSEEK_BASE_URL ?? "https://api.deepseek.com/v1",
    apiKey: process.env.DEEPSEEK_API_KEY,
    model: process.env.DEEPSEEK_MODEL ?? "deepseek-v4-flash",
  },
} as const;

export type PlaybackProvider = keyof typeof definitions;

export function configuredProviders() {
  return (Object.keys(definitions) as PlaybackProvider[]).filter(
    (name) => Boolean(definitions[name].apiKey),
  );
}

export function playbackModel(requested?: string) {
  const fallback = process.env.PLAYBACK_AI_PROVIDER ?? "minimax";
  const name = (requested || fallback) as PlaybackProvider;
  const definition = definitions[name];
  if (!definition || !definition.apiKey) {
    throw new Error(`Playback provider is unavailable: ${name}`);
  }
  const provider = createOpenAICompatible({
    name,
    baseURL: definition.baseURL,
    apiKey: definition.apiKey,
    transformRequestBody: name === "minimax"
      ? (body) => {
          const { max_tokens: maxCompletionTokens, ...rest } = body;
          return {
            ...rest,
            ...(maxCompletionTokens == null ? {} : { max_completion_tokens: maxCompletionTokens }),
          };
        }
      : undefined,
  });
  return { name, model: provider(definition.model) };
}
