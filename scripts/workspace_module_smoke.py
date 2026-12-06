"""Exercise the actual offline bundle's native ES module entry point."""
import subprocess


def verify_workspace_bundle(directory, bundle, port):
    if __package__:
        from .workspace_smoke import workspace_response
    else:
        from workspace_smoke import workspace_response
    status, _, vendor = workspace_response(port, "GET", "/web/assets/vendor.js")
    if status != 200:
        raise RuntimeError("installed vendor module unavailable")
    (directory / "package.json").write_text('{"type":"module"}', encoding="utf-8")
    (directory / "vendor.js").write_bytes(vendor)
    module = directory / "workspace.mjs"
    module.write_bytes(bundle)
    # The entry reads its single named DOM mount and performs no network work
    # when a non-workspace document imports it.
    subprocess.run(["node", "--input-type=module", "-e",
                    "globalThis.document={getElementById(id){if(id!=='workflow-workspace') throw Error(id);"
                    "return null}}; await import('./workspace.mjs')"],
                   cwd=directory, check=True, capture_output=True, timeout=10)
