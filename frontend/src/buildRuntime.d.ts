// Minimal Node build-config typing; these APIs never enter the browser bundle.
declare module "node:fs" {
  export function readFileSync(path: URL | string, encoding: "utf8"): string;
  export function existsSync(path: URL | string): boolean;
}
declare module "node:url" {
  export function fileURLToPath(path: URL | string): string;
}
declare module "node:path" {
  const path: { join(...parts: string[]): string };
  export default path;
}
declare module "node:child_process" {
  export function spawnSync(command: string, args: string[], options: {
    cwd: string; encoding: "utf8"; windowsHide: boolean;
    env: Record<string, string | undefined>;
  }): { status: number | null; stdout: string; stderr: string; error?: Error & { code?: string } };
}
