"""Standalone MCP test (no LLM): list tools, call reads, dry-run a write, prove T4 + namespace guards."""
from .mcp_client import mcp_call, mcp_list_tools


def main() -> None:
    print("== tools ==")
    for t in mcp_list_tools():
        print(f"  {t['name']}: {t['description']}")

    print("\n== get_pvc(demo) ==")
    print(" ", mcp_call("get_pvc", namespace="demo"))

    print("\n== get_deployment(demo, order-api) ==")
    print(" ", mcp_call("get_deployment", namespace="demo", name="order-api"))

    print("\n== patch_pvc_size dry-run (demo) ==")
    print(" ", mcp_call("patch_pvc_size", namespace="demo", name="data-postgres-0", new_size="1500Mi", dry_run=True))

    print("\n== T4 delete_resource (must be forbidden) ==")
    print(" ", mcp_call("delete_resource", namespace="demo", kind="deployment", name="order-api"))

    print("\n== namespace guard: get_pods(kube-system) (must be rejected) ==")
    print(" ", mcp_call("get_pods", namespace="kube-system"))


if __name__ == "__main__":
    main()
