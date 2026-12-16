import { defineConfig, type Options } from "tsup";

const common: Options = {
  format: ["esm", "cjs"],
  sourcemap: true,
  treeshake: true,
  external: ["bun", "typescript"],
  removeNodeProtocol: false,
};

export default defineConfig([
  {
    ...common,
    // Build the main entry separately so type-only tool schemas stay local.
    entry: ["src/index.ts"],
    // tsup externalizes peers. Bundle the API interfaces via a dev-only alias
    // so the root declarations also work without OpenTelemetry installed.
    dts: { resolve: ["otel-api-types", /^\.\.?\//] },
  },
  {
    ...common,
    entry: [
      "src/transform/index.ts",
      "src/transform/plugins/vite.ts",
      "src/transform/plugins/esbuild.ts",
      "src/bun.ts",
      "src/node-loader.ts",
      "src/loader.ts",
    ],
    dts: true,
  },
]);
