// Runs the Upload page's tus code (extracted from app/templates/upload.html) against a live server, with faults
// injected into fetch. Usage: node browser_upload.mjs <base url> <token>. Prints "PASS" or the failed check.
import { readFileSync } from "node:fs";
import { createHash } from "node:crypto";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const html = readFileSync(join(dirname(fileURLToPath(import.meta.url)), "../app/templates/upload.html"), "utf8");
const code = html.slice(html.indexOf("// tus 1.0"), html.indexOf("// the grid of what was uploaded"));
const [BASE, TOKEN] = process.argv.slice(2);
const realFetch = globalThis.fetch;
let fault = null, log = [];
globalThis.fetch = async (u, o = {}) => {
  const method = o.method || "GET";
  log.push(method);
  const f = fault && fault(method, u);
  if (f === "drop") throw new TypeError("network down");
  if (f && f.status) return new Response(null, { status: f.status, headers: f.headers || {} });
  return realFetch(u.startsWith("http") ? u : BASE + u, o);
};
const store = new Map();
globalThis.localStorage = { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, v), removeItem: (k) => store.delete(k) };
const H = { Authorization: `Bearer ${TOKEN}` };
const sha256 = async (file) => createHash("sha256").update(Buffer.from(await file.arrayBuffer())).digest("hex");
const TXT = { hashing: "hashing…", stored: "already stored", uploaded: "uploaded", failed: "FAILED", nothing: "Nothing uploaded yet." };
const uploadOne = new Function("H", "CHUNK", "sha256", "TARGET", "TXT", code + "; return uploadOne;")(H, 300000, sha256, "", TXT);
const content = (n, seed) => Buffer.from(Array.from({ length: n }, (_, i) => (i + seed) % 251));
const bar = {};
let failed = 0;
const check = (ok, what) => { if (!ok) { failed++; console.log("FAIL", what); } };
const count = (m) => log.filter((x) => x === m).length;
const listed = async (path) => (await realFetch(`${BASE}/api/v1/files/${path}`, { headers: H })).status;

// 1. a dropped connection: the next run continues from the server's offset, and sends only what is missing
let patches = 0;
fault = (m) => (m === "PATCH" && ++patches === 2 ? "drop" : null);
const a = new File([content(1_000_000, 1)], "resume.bin");
try { await uploadOne(a, "Plane1/Unknown-A", bar, {}); check(false, "the dropped upload should throw"); } catch (e) { /* expected */ }
check(store.size === 1, "the unfinished upload is remembered");
fault = null; log = [];
let r = await uploadOne(a, "Plane1/Unknown-B", bar, {});  // another generated folder name: the saved folder must win
check(r.text === "uploaded" && count("PATCH") === 3 && count("POST") === 0, `resume sends the rest only (${JSON.stringify(log)})`);
check(await listed("Plane1/Unknown-A/resume.bin") === 200 && await listed("Plane1/Unknown-B/resume.bin") === 404, "the file is in the first folder");
check(store.size === 0, "the record is cleared when done");

// 2. a server error while resyncing after a 409 stops with an error: no restart from zero, no endless loop
const b = new File([content(700_000, 2)], "resync.bin");
let first = true;
fault = (m) => (m === "PATCH" && first ? (first = false, { status: 409 }) : m === "HEAD" ? { status: 503 } : null);
log = [];
try { await uploadOne(b, "Plane1", bar, {}); check(false, "a failed resync should throw"); } catch (e) { check(/offset/.test(e.message), `message: ${e.message}`); }
check(count("HEAD") <= 2 && count("PATCH") <= 2, `bounded requests (${JSON.stringify(log)})`);

// 3. an answer without a usable offset is an error, not "uploaded"
const c = new File([content(500_000, 3)], "weird.bin");
fault = (m) => (m === "PATCH" ? { status: 204, headers: { "Upload-Offset": "soon" } } : null);
try { r = await uploadOne(c, "Plane1", bar, {}); check(false, `should not report ${r.text}`); } catch (e) { check(/unusable offset/.test(e.message), `message: ${e.message}`); }
check(await listed("Plane1/weird.bin") === 404, "nothing was stored");

// 3b. a HEAD offset past the end of the file is an error, not "uploaded"
const c2 = new File([content(400_000, 6)], "past.bin");
let heads = 0;
fault = (m) => (m === "PATCH" ? { status: 409 } : m === "HEAD" ? (heads++, { status: 200, headers: { "Upload-Offset": "999999999" } }) : null);
try { r = await uploadOne(c2, "Plane1", bar, {}); check(false, `should not report ${r.text}`); } catch (e) { check(/offset/.test(e.message), `message: ${e.message}`); }
check(await listed("Plane1/past.bin") === 404, "nothing stored for the offset past the end");

// 3c. a vehicle literally named "auto" does not share the saved folder of untargeted uploads
const keys = [];
globalThis.localStorage.setItem = (k) => keys.push(k);
fault = (m) => (m === "PATCH" ? "drop" : null);
try { await uploadOne(new File([content(400_000, 7)], "k.bin"), "Plane1/Unknown-K", bar, {}); } catch (e) { /* the drop */ }
check(keys.length === 1 && keys[0].startsWith("apcloud-upload:none:"), `key ${keys[0]}`);

// 4. the same content again is "already stored", including when the name was suffixed by a conflict
fault = null;
const d1 = new File([content(1000, 4)], "same.bin"), d2 = new File([content(1000, 5)], "same.bin");
await uploadOne(d1, "Plane1", bar, {});
await uploadOne(d2, "Plane1", bar, {});
check((await uploadOne(d2, "Plane1", bar, {})).text === "already stored", "the conflict-named copy counts as stored");
console.log(failed ? `${failed} failures` : "PASS");
process.exit(failed ? 1 : 0);
