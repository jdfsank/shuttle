from pathlib import Path

from shuttle.analysis import graph


def test_client_calls_record_only_methods_that_can_be_inferred(tmp_path):
    (tmp_path / "api.ts").write_text(
        "export async function api(path: string, init?: RequestInit) {\n"
        "  return fetch(`/api${path}`, { ...init, headers: { ...init?.headers } })\n"
        "}\n"
    )
    (tmp_path / "items.tsx").write_text(
        "fetch('/api/items')\n"
        "fetch('/api/items', { method: 'POST' })\n"
        "fetch('/api/items', { headers: { method: 'POST' } })\n"
        "fetch('/api/items', { method: requestMethod })\n"
        "fetch('/api/items', options)\n"
        "fetch('/api/items', { ...options, method: 'POST' })\n"
        "fetch('/api/items', { method: 'POST', method: 'GET' })\n"
        "fetch('/api/items', { method: 'POST', [methodKey]: 'PUT' })\n"
        "fetch('/api/items', { [methodKey]: 'PUT', method: 'POST' })\n"
        "axios.get('/api/items')\n"
        "axios.post('/api/items')\n"
        "useSWR('/api/items')\n"
        "useQuery('/api/items')\n"
        "api('/items')\n"
        "api('/items', { method: 'PATCH' })\n"
        "api('/items', options)\n"
    )

    calls = {
        edge["line"]: edge.get("request_method")
        for edge in graph(tmp_path)["edges"]
        if edge["kind"] == "calls_api" and edge["path"] == "items.tsx"
    }

    assert calls == {
        1: "GET",
        2: "POST",
        3: "GET",
        4: None,
        5: None,
        6: None,
        7: "GET",
        8: None,
        9: "POST",
        10: "GET",
        11: "POST",
        12: None,
        13: None,
        14: "GET",
        15: "PATCH",
        16: None,
    }


def test_api_wrapper_method_requires_transparent_fetch_forwarding(tmp_path):
    (tmp_path / "api.ts").write_text(
        "export async function api<T>(path: string, init?: RequestInit): Promise<T> {\n"
        "  return fetch(`/api${path}`, {\n"
        "    ...init,\n"
        "    headers: { 'Content-Type': 'application/json', ...init?.headers },\n"
        "  })\n"
        "}\n"
    )
    (tmp_path / "calls.ts").write_text("api('/items', { method: 'POST' })\n")

    call = next(
        edge
        for edge in graph(tmp_path)["edges"]
        if edge["kind"] == "calls_api" and edge["path"] == "calls.ts"
    )

    assert call.get("request_method") == "POST"
    assert call["target"] == "route:/api/items"

    (tmp_path / "api.ts").write_text(
        "export function api(path: string, init?: RequestInit) {\n"
        "  return fetch(path)\n"
        "}\n"
    )
    call = next(
        edge
        for edge in graph(tmp_path)["edges"]
        if edge["kind"] == "calls_api" and edge["path"] == "calls.ts"
    )
    assert "request_method" not in call


def test_repository_api_wrapper_and_overriding_wrappers_are_classified(tmp_path):
    repository_root = Path(__file__).resolve().parents[2]
    (tmp_path / "api.ts").write_text((repository_root / "web/src/api.ts").read_text())
    (tmp_path / "calls.ts").write_text(
        "api('/items', { method: 'POST' })\napi('/items')\n"
    )

    calls = {
        edge["line"]: edge
        for edge in graph(tmp_path)["edges"]
        if edge["kind"] == "calls_api" and edge["path"] == "calls.ts"
    }
    assert calls[1]["request_method"] == "POST"
    assert calls[1]["target"] == "route:/api/items"
    assert calls[2]["request_method"] == "GET"

    wrappers = [
        "fetch(`/api${path}`, { ...init, method: 'POST' })",
        "fetch(`/api${path}`, { headers: { ...init }, method: 'POST' })",
        "fetch(`/api${path}`, { ...init, ...baseOptions })",
    ]
    for call in wrappers:
        (tmp_path / "api.ts").write_text(
            "function api<T>(path: string, init?: RequestInit): Promise<T> {\n"
            f"  return {call}\n"
            "}\n"
        )
        result = graph(tmp_path)
        caller = next(
            edge
            for edge in result["edges"]
            if edge["kind"] == "calls_api" and edge["path"] == "calls.ts"
        )
        assert "request_method" not in caller
