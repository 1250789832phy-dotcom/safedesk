import assert from "node:assert/strict";
import test from "node:test";
import * as composition from "./compose-workbench.mjs";
const { patchCanvasHost, patchNativeWorkspace, patchRepositoryLink } = composition;

test("the right assistant is a sibling of the native canvas with the live selection", () => {
  const original = 'import { createWorkspace } from "/di-gi/ui/workspace.js"; // DI-GI workspace\nlet pZ=!1;function kpt(){};d.jsx(n4,{parentSignal:n.scope.signal,open:oe,onInsert:Rl,onClose:()=>ve(!1)})]})]})}';
  const patched = composition.patchProductionAssistant(original);
  assert.match(patched, /createProductionAssistant/);
  assert.match(patched, /DigiProductionAssistant,\{[^}]*selected:x\.filter\(ue=>C\.has\(ue\.id\)\)/);
  assert.match(patched, /readVideo:\(key,url\)=>Sf\(key,url,/);
  assert.equal(composition.patchProductionAssistant(patched), patched);
});

test("DI-GI owns its routes before the native canvas server handles requests", () => {
  const original = '    http.on("request", createCanvasHttpApp(config2, session, { storage, web: middleware, plugins, tasks }));';
  const result = patchCanvasHost(original, "file:///digi/worker.mjs");
  assert.match(result, /import \{ serveWorkbenchRequest \} from "file:\/\/\/digi\/worker\.mjs"/);
  assert.match(result, /serveWorkbenchRequest\(req, res\) \|\| canvasHttpApp\(req, res\)/);
  assert.equal(patchCanvasHost(result, "file:///digi/worker.mjs"), result);
});

test("the workspace is built into the canvas side rail and does not replace the canvas tab", () => {
  const original = 'selectedTab:"builtin:canvas",width:dht,panelOpen:!1,panelMounted:!1;' +
    'jr.extensions.contribute(uy,{id:"builtin:canvas",value:{title:"画布",Content:bpt}})';
  assert.equal(typeof patchNativeWorkspace, "function");
  const result = patchNativeWorkspace(original);
  assert.match(result, /import.*\/di-gi\/ui\/workspace\.js/);
  assert.match(result, /selectedTab:"builtin:di-gi",width:dht,panelOpen:!0,panelMounted:!0/);
  assert.match(result, /jr\.extensions\.contribute\(uy,\{id:"builtin:di-gi"/);
  assert.match(result, /id:"builtin:canvas",value:\{title:"画布"/);
  assert.equal(patchNativeWorkspace(result), result);
  assert.throws(() => patchNativeWorkspace("unsupported canvas build"));
});

test("only the GitHub toolbar link is changed, and patching it again is safe", () => {
  const upstream = "https://github.com/basketikun/infinite-canvas";
  const original = `href:"${upstream}",target:"_blank",rel:"noreferrer","aria-label":"GitHub";license="${upstream}"`;
  const patched = patchRepositoryLink(original);
  assert.match(patched, /href:"https:\/\/github\.com\/1250789832phy-dotcom\/DI-GI"/);
  assert.ok(patched.includes(`license="${upstream}"`));
  assert.equal(patchRepositoryLink(patched), patched);
  assert.throws(() => patchRepositoryLink("missing link"));
});
