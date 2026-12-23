/** Test the built package outside the workspace, where dev dependencies cannot mask missing peers. */
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import {
  cpSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";

const providers = {
  openai: "OpenAIProvider",
  "@anthropic-ai/sdk": "AnthropicProvider",
  "@google/genai": "GoogleProvider",
};

if (process.argv[2] === "check") {
  const selected = process.argv[3];
  const require = createRequire(import.meta.url);
  for (const { llm, ops } of [
    await import("mirascope"),
    require("mirascope"),
  ]) {
    assert.equal(llm.model("openai/gpt-4o").modelId, "openai/gpt-4o");
    assert.equal(typeof ops.trace, "function");
    for (const [name, provider] of Object.entries(providers)) {
      const create = () => new llm[provider]({ apiKey: "test" });
      if (name === selected) assert.doesNotThrow(create);
      else
        assert.throws(create, { message: new RegExp("npm install " + name) });
    }
  }
} else {
  const { dependencies } = JSON.parse(readFileSync("package.json", "utf8"));
  const root = mkdtempSync(join(tmpdir(), "mirascope-optional-"));
  try {
    for (const peer of ["none", ...Object.keys(providers)]) {
      const cwd = join(root, peer);
      const modules = join(cwd, "node_modules");
      const sdk = join(modules, "mirascope");
      mkdirSync(sdk, { recursive: true });
      cpSync("dist", join(sdk, "dist"), { recursive: true });
      cpSync("package.json", join(sdk, "package.json"));
      for (const name of [
        ...Object.keys(dependencies),
        ...(peer === "none" ? [] : [peer]),
      ]) {
        const target = join(modules, name);
        mkdirSync(dirname(target), { recursive: true });
        symlinkSync(resolve("node_modules", name), target, "junction");
      }
      cpSync(process.argv[1], join(cwd, "check.mjs"));
      execFileSync(process.execPath, ["check.mjs", "check", peer], {
        cwd,
        stdio: "inherit",
      });
      if (peer === "none") {
        writeFileSync(
          join(cwd, "consumer.mts"),
          'import {llm} from "mirascope"; const id: string = llm.model("openai/gpt-4o").modelId;',
        );
        execFileSync(
          process.execPath,
          [
            resolve("node_modules/typescript/bin/tsc"),
            "--strict",
            "--noEmit",
            "--module",
            "nodenext",
            "--target",
            "es2022",
            "consumer.mts",
          ],
          { cwd, stdio: "inherit" },
        );
      }
      console.log("Passed with provider SDK:", peer);
    }
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
}
