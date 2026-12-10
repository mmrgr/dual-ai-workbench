import { defineConfig } from "vite";
import { viteSingleFile } from "vite-plugin-singlefile";
import fs from "node:fs";
import path from "node:path";

function renameToAppHtml() {
  return {
    name: "rename-to-app-html",
    closeBundle() {
      const outDir = path.resolve(__dirname, "../ui");
      const src = path.join(outDir, "index.html");
      const dest = path.join(outDir, "app.html");
      if (fs.existsSync(src)) {
        fs.renameSync(src, dest);
      }
    },
  };
}

export default defineConfig({
  plugins: [viteSingleFile(), renameToAppHtml()],
  build: {
    outDir: path.resolve(__dirname, "../ui"),
    emptyOutDir: false,
    cssCodeSplit: false,
    assetsInlineLimit: 100_000_000,
    rollupOptions: {
      input: path.resolve(__dirname, "index.html"),
      output: {
        entryFileNames: "app.js",
      },
    },
  },
});
