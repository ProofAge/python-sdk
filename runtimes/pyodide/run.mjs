// Runs the installed wheel under Pyodide in Node, the way a Cloudflare Python Worker would:
// the async client goes through fetch, the sync client must refuse with a clear error.
//
//   node run.mjs <wheel> <stand-in base url>
import fs from "node:fs";
import path from "node:path";
import { loadPyodide } from "pyodide";

const [wheel, base] = process.argv.slice(2);
const pyodide = await loadPyodide({ stdout: (line) => console.log(line) });
await pyodide.loadPackage(["micropip"]);
pyodide.FS.mkdirTree("/w");
const name = path.basename(wheel);
pyodide.FS.writeFile(`/w/${name}`, fs.readFileSync(wheel));
pyodide.globals.set("WHEEL", `emfs:/w/${name}`);
pyodide.globals.set("BASE", base);

await pyodide.runPythonAsync(`
import micropip, sys
await micropip.install(WHEEL)
import httpx, pydantic, proofage
from proofage import AsyncProofAge, ConfigurationError, ProofAge, AuthenticationError

print(f"proofage {proofage.__version__} on Pyodide, Python {sys.version.split()[0]}, "
      f"httpx {httpx.__version__}, pydantic {pydantic.VERSION}, platform {sys.platform}")
assert sys.platform == "emscripten"
keys = dict(api_key="pk_test_runtime", secret_key="sk_test_runtime_secret", base_url=BASE)
failed = []

def check(label, ok):
    print(("✓ " if ok else "✗ ") + label)
    if not ok:
        failed.append(label)

try:
    ProofAge(**keys)
    check("sync ProofAge() refuses under Pyodide", False)
except ConfigurationError as exc:
    check("sync ProofAge() refuses under Pyodide with a clear error", "AsyncProofAge" in str(exc))

async def main():
    client = AsyncProofAge(**keys, retry_delay=0.05)
    got = await client.verifications.get("p-1")
    check("async signed GET through fetch", got.id == "p-1")
    made = await client.verifications.create(external_id="u-1")
    check("async signed POST through fetch", bool(made.url))
    await client.verifications.upload_media("p-1", file=b"jpeg-bytes", type="selfie")
    check("async signed multipart through fetch", True)
    listed = await client.verifications.list(status=["pending", "approved"], limit=5)
    check("async list with a normalised query", len(listed.data) == 1)
    flaky = await client.verifications.get("flaky-pyodide")
    check("a retry sleeps (503, then 200)", flaky.id == "flaky-pyodide")
    try:
        await AsyncProofAge(**{**keys, "secret_key": "sk_wrong"}, retry_attempts=1).verifications.get("p-1")
        check("a wrong secret is refused", False)
    except AuthenticationError:
        check("a wrong secret is refused", True)

await main()
if failed:
    raise SystemExit("FAILED: " + ", ".join(failed))
print("OK")
`);
