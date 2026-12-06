import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { appendFileSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { defineConfig } from "vite";
export default defineConfig({
  define: {
    __WORKSPACE_CATALOG__: process.env.WORKSPACE_CATALOG
      ? readFileSync(process.env.WORKSPACE_CATALOG, "utf8").trim()
      : execFileSync("python3", ["../scripts/export_contracts.py", "--workspace-catalog"], {
      cwd: fileURLToPath(new URL(".", import.meta.url)), encoding: "utf8",
    }).trim(),
  },
  plugins: [{
    name: "dagre-bundled-graphlib-license",
    apply: "build",
    writeBundle({ dir }) {
      // Dagre's published ESM inlines graphlib before Vite resolves the module graph.
      const root = new URL("./node_modules/@dagrejs/graphlib/", import.meta.url);
      const dependency = JSON.parse(readFileSync(new URL("package.json", root), "utf8"));
      const notices = join(dir, "licenses.md");
      const title = `## ${dependency.name} - ${dependency.version} (${dependency.license})`;
      if (!readFileSync(notices, "utf8").includes(title)) {
        const license = readFileSync(new URL("LICENSE", root), "utf8");
        appendFileSync(notices, "\n" + title + "\n\n" + license);
      }
    },
  }],
  build: {
    outDir: "assets",
    lib: {
      entry: "src/workspace.tsx",
      formats: ["es"],
      fileName: () => "workspace.js",
      cssFileName: "workspace",
    },
    rolldownOptions: {
      output: {
        chunkFileNames: "[name].js",
        codeSplitting: { groups: [{ name: "vendor", test: /node_modules/ }] },
      },
    },
    // The installed UI serves only local, inventoried files.
    license: { fileName: "licenses.md" },
    sourcemap: false,
    emptyOutDir: true,
  },
});
