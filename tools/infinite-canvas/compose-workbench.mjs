import { readFileSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { patchInstalledBundle } from "./patch-sponsor-channels.mjs";

const nativeHandler = '    http.on("request", createCanvasHttpApp(config2, session, { storage, web: middleware, plugins, tasks }));';
const bridgeImport = /^import \{ serveWorkbenchRequest \} from "file:[^"\r\n]+"; \/\/ DI-GI bridge$/m;
const upstreamRepository = "https://github.com/basketikun/infinite-canvas";
const workbenchRepository = "https://github.com/1250789832phy-dotcom/DI-GI";
const toolbarLink = (url) => `href:"${url}",target:"_blank",rel:"noreferrer","aria-label":"GitHub"`;
const docsEntry = '{id:"builtin:docs",type:"external",title:"文档",icon:d.jsx(mT,{className:"size-4"}),href:iwe},';
const nativeTab = 'jr.extensions.contribute(uy,{id:"builtin:canvas",value:{title:"画布",Content:bpt}})';
const defaultTabs = 'selectedTab:"builtin:canvas",width:dht,panelOpen:!1,panelMounted:!1';
const digiTabs = 'selectedTab:"builtin:di-gi",width:dht,panelOpen:!0,panelMounted:!0';
const uiImport = 'import { createWorkspace } from "/di-gi/ui/workspace.js"; // DI-GI workspace';
const describeLegacy = '  async describe(state, id4, directory = path4.join(this.root, id4)) {';
const retireLegacy = '    if (process.env.DIGI_PYTHON && id4 === "safedesk-materials") return null; // DI-GI native workspace';

export function patchNativeWorkspace(source) {
  if (source.startsWith(uiImport) && source.includes(digiTabs)) return source;
  if (source.split(nativeTab).length !== 2 || source.split(defaultTabs).length !== 2) {
    throw new Error("Unsupported Infinite Canvas side rail");
  }
  return uiImport + "\n" + source.replace(defaultTabs, digiTabs).replace(nativeTab, () =>
    'jr.extensions.contribute(uy,{id:"builtin:di-gi",value:{title:"素材库",Content:createWorkspace(O,Eg)}}),' + nativeTab);
}

export function patchProductionAssistant(source) {
  const marker = 'const DigiProductionAssistant=createProductionAssistant(O);';
  if (source.includes(marker)) return source.replace("readVideo:(key,url)=>XS(key,url,", "readVideo:(key,url)=>Sf(key,url,");
  const anchor = 'let pZ=!1;function kpt()';
  const end = 'd.jsx(n4,{parentSignal:n.scope.signal,open:oe,onInsert:Rl,onClose:()=>ve(!1)})]})]})}';
  if (!source.includes(uiImport) || source.split(anchor).length !== 2 || source.split(end).length !== 2)
    throw new Error("Unsupported Infinite Canvas production assistant slot");
  return source.replace(uiImport, uiImport+'\nimport { createProductionAssistant } from "/di-gi/ui/workspace.js";')
    .replace(anchor, marker+anchor)
    .replace(end, 'd.jsx(n4,{parentSignal:n.scope.signal,open:oe,onInsert:Rl,onClose:()=>ve(!1)})]}),G?d.jsx(DigiProductionAssistant,{key:G.scope.projectId,selected:x.filter(ue=>C.has(ue.id)),resolve:ue=>ur(ue,"render",G.scope),readImage:(key,url)=>Ds(key,url,{signal:G.scope.signal}),readVideo:(key,url)=>Sf(key,url,{signal:G.scope.signal}),insert:asset=>Rl(asset,G.scope.signal)}):null]})}');
}

function removeDocsEntry(source) {
  const configEntry = '{id:"builtin:config",type:"action"';
  if (source.includes(`return[${docsEntry}${configEntry}`)) return source.replace(docsEntry, "");
  if (source.includes(`return[${configEntry}`) && !source.includes('id:"builtin:docs"')) return source;
  throw new Error("Unsupported Infinite Canvas documentation toolbar entry");
}

export function patchRepositoryLink(source) {
  const original = toolbarLink(upstreamRepository);
  const replacement = toolbarLink(workbenchRepository);
  const originals = source.split(original).length - 1;
  const replacements = source.split(replacement).length - 1;
  if (originals === 1 && replacements === 0) return source.replace(original, replacement);
  if (originals === 0 && replacements === 1) return source;
  throw new Error("Unsupported Infinite Canvas GitHub toolbar link");
}

export function patchCanvasHost(source, workerUrl) {
  const declaration = 'import { serveWorkbenchRequest } from ' + JSON.stringify(workerUrl) + '; // DI-GI bridge';
  if (bridgeImport.test(source)) return source.replace(bridgeImport, () => declaration);
  if (source.split(nativeHandler).length !== 2) throw new Error("Unsupported Infinite Canvas server build");
  return source.replace(nativeHandler, () => [
    "    const canvasHttpApp = createCanvasHttpApp(config2, session, { storage, web: middleware, plugins, tasks });",
    '    http.on("request", (req, res) => serveWorkbenchRequest(req, res) || canvasHttpApp(req, res));',
  ].join("\n")).replace(/^(#![^\r\n]*\r?\n)?/, "$&" + declaration + "\n");
}

const upstream = new URL("./node_modules/@basketikun/infinite-canvas/dist/index.js", import.meta.url);
export function composeInstalledWorkbench() {
  const browserBundle = patchInstalledBundle();
  const browserSource = readFileSync(browserBundle, "utf8");
  const browserResult = patchProductionAssistant(patchNativeWorkspace(removeDocsEntry(patchRepositoryLink(browserSource))));
  if (browserSource !== browserResult) writeFileSync(browserBundle, browserResult, "utf8");
  const source = readFileSync(upstream, "utf8");
  if (!source.includes(describeLegacy)) throw new Error("Unsupported Infinite Canvas plugin catalog");
  const result = patchCanvasHost(source, new URL("./workbench-worker.mjs", import.meta.url).href)
    .replace(describeLegacy + (source.includes(retireLegacy) ? "\n" + retireLegacy : ""), describeLegacy + "\n" + retireLegacy)
    .replace('var CONFIG_DIR = path.join(os.homedir(), ".infinite-canvas");',
             'var CONFIG_DIR = process.env.DIGI_MCP_CONFIG_DIR || path.join(os.homedir(), ".infinite-canvas");')
    .replace("    if (process.env.DIGI_PYTHON) console.error(error); // DI-GI diagnostics\n", "");
  if (source !== result) writeFileSync(upstream, result, "utf8");
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) composeInstalledWorkbench();
