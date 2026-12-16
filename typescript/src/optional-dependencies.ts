import { createRequire } from "node:module";

// Provider constructors and the tracing API are synchronous in both package formats.
const requirePeer = createRequire(import.meta.url);

export function optionalPeer<T>(name: string): () => T {
  let loaded: T;
  return () => {
    if (loaded === undefined) {
      // Only translate a missing peer. Errors inside an installed package must surface.
      try {
        requirePeer.resolve(name);
      } catch (cause) {
        throw new Error(
          `Missing optional dependency '${name}'. Install it with ` +
            `'npm install ${name}'.`,
          { cause },
        );
      }
      loaded = requirePeer(name) as T;
    }
    return loaded;
  };
}

export const openai = optionalPeer<typeof import("openai")>("openai");
export const anthropic =
  optionalPeer<typeof import("@anthropic-ai/sdk")>("@anthropic-ai/sdk");
export const google =
  optionalPeer<typeof import("@google/genai")>("@google/genai");
export const otel =
  optionalPeer<typeof import("@opentelemetry/api")>("@opentelemetry/api");
