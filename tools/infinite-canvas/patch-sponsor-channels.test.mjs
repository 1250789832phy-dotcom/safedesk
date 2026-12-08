import test from "node:test";
import assert from "node:assert/strict";
import { patchSource } from "./patch-sponsor-channels.mjs";

const bundle = [
  'const wnt=[{id:"demo",name:"赞助渠道",website:"https://example.com"}],Cue=1024;',
  'function wdt({onPick:e}){return wnt.map(e)}function Odt(e){return e}',
  'function Channels({customChannels,sponsors}){return customChannels.map(x=>x.name)}',
  'render({customChannels:channels,sponsors:s?d.jsx(wdt,{onPick:u}):void 0})'
].join("\n");

test("removes sponsor recommendations while retaining custom channel rendering", () => {
  const patched = patchSource(bundle);
  assert.doesNotMatch(patched, /赞助渠道|wdt\(|https:\/\/example\.com/);
  assert.match(patched, /customChannels:channels/);
  assert.doesNotMatch(patched, /sponsors:enabled\?/);
});
