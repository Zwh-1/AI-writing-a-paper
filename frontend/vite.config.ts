import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { existsSync, readFileSync } from "node:fs";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import path from "node:path";

declare const process: { env: Record<string, string | undefined> };

const root = fileURLToPath(new URL("../", import.meta.url));
function writeBuildIdentity(frontend: boolean) {
  const candidates = [process.env.PAPER_PYTHON, path.join(root, ".runtime/python/python.exe"), "python3", "python"].filter(Boolean) as string[];
  for (const python of candidates) {
    const output = path.join(root, frontend ? ".runtime/frontend-prebuild-identity.json" : ".runtime/frontend-build-verified.json");
    const args = ["-X", "utf8", path.join(root, "scripts/build_runtime_manifest.py"), "--root", root, "--output", output,
      ...(frontend ? ["--frontend"] : ["--reuse-source"])];
    const result = spawnSync(python, args, { cwd: root, encoding: "utf8", windowsHide: true, env: { ...process.env, PYTHONUTF8: "1" } });
    if (result.error && result.error.code === "ENOENT") continue;
    if (result.error || result.status !== 0) throw new Error("Cannot verify frontend build identity: " + (result.stderr || result.error?.message));
    return;
  }
  throw new Error("Python was not found for frontend build identity verification.");
}

export default defineConfig(({ command }) => {
  if (command === "build") writeBuildIdentity(true);
  const identityPath = path.join(root, "frontend/public/build-info.json");
  const runtimeBuild = existsSync(identityPath) ? JSON.parse(readFileSync(identityPath, "utf8")) : null;
  return {
    plugins: [react(), { name: "verify-runtime-source", apply: "build" as const, closeBundle() { writeBuildIdentity(false); } }],
    define: { __RUNTIME_FRONTEND_BUILD__: JSON.stringify(runtimeBuild) },
    server: { proxy: { "/api": "http://127.0.0.1:8765" } },
    build: {
      emptyOutDir: false,
      sourcemap: false,
      rollupOptions: {
        output: {
          manualChunks(id) {
            if (id.includes("node_modules")) {
              if (id.includes("@tiptap") || id.includes("prosemirror")) return "editor";
              if (id.includes("react")) return "react";
              if (id.includes("lucide")) return "icons";
            }
          },
        },
      },
    },
  };
});
