import { readdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const UI_ASSETS = join(HERE, "node_modules", "@basketikun", "infinite-canvas", "dist", "ui", "assets");

export function patchSource(source) {
  let patched = source;
  const sponsorList = /const wnt=\[[\s\S]*?\],Cue=1024;/;
  const sponsorPanel = /function wdt\(\{onPick:e\}\)\{[\s\S]*?\}function Odt\(e\)/;
  const sponsorEntry = /,sponsors:s\?d\.jsx\(wdt,\{onPick:u\}\):void 0/;

  if (sponsorList.test(patched)) patched = patched.replace(sponsorList, "const Cue=1024;");
  if (sponsorPanel.test(patched)) patched = patched.replace(sponsorPanel, "function Odt(e)");
  if (sponsorEntry.test(patched)) patched = patched.replace(sponsorEntry, "");

  if (patched === source && /const wnt=|function wdt\(\{onPick:e\}\)|sponsors:s\?d\.jsx\(wdt/.test(source)) {
    throw new Error("Infinite Canvas sponsor section was found but could not be fully removed; the pinned UI bundle may have changed.");
  }
  return patched;
}

export function patchInstalledBundle() {
  const bundles = readdirSync(UI_ASSETS).filter((name) => /^mermaid-.*\.js$/.test(name));
  const file = bundles.map((name) => join(UI_ASSETS, name)).find((path) => {
    const source = readFileSync(path, "utf8");
    return source.includes("builtin:channels") && source.includes("function vdt({signal:e})");
  });
  if (!file) throw new Error("Could not find the Infinite Canvas settings bundle containing channel settings.");

  const source = readFileSync(file, "utf8");
  const patched = patchSource(source);
  if (patched !== source) writeFileSync(file, patched, "utf8");
  return file;
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  try {
    const file = patchInstalledBundle();
    console.log(`已移除无限画布设置中的赞助商渠道：${file}`);
  } catch (error) {
    console.error(`无法应用赞助商渠道移除补丁：${error.message}`);
    process.exitCode = 1;
  }
}
