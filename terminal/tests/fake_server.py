"""Synthetic app-server protocol peer for deterministic tests; never calls a model."""

import json
import sys


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] != "-c" else "normal"
    overrides = {}
    for position, arg in enumerate(sys.argv[:-1]):
        if arg == "-c":
            key, value = sys.argv[position + 1].split("=", 1)
            overrides[key] = json.loads(value)
    turn = 0
    pending_turn = None
    for line in sys.stdin:
        message = json.loads(line)
        method, request_id = message.get("method"), message.get("id")
        if method == "initialized":
            continue
        if method == "initialize":
            send({"id": request_id, "result": {"userAgent": "synthetic"}})
        elif method == "config/read":
            features = {key.removeprefix("features."): value for key, value in overrides.items() if key.startswith("features.")}
            if mode == "unsafe":
                features["shell_tool"] = True
            if mode == 'disabled-host':
                features['code_mode_host'] = False
            send({"id": request_id, "result": {"config": {"features": features, "web_search": "disabled", "mcp_servers": {"synthetic": {}}}}})
        elif method == "thread/start":
            params = message["params"]
            if {tool['name'] for tool in params['dynamicTools']} != {'debugger_inspect', 'debugger_partition'}:
                raise AssertionError('Unexpected tools registered')
            if params["config"].get("mcp_servers.synthetic.enabled") is not False:
                raise AssertionError("MCP integration not disabled")
            sandbox = "externalSandbox" if mode == "bad-sandbox" else "readOnly"
            send({"id": request_id, "result": {"thread": {"id": "synthetic-thread"}, "sandbox": {"type": sandbox}}})
        elif method == "turn/start":
            turn += 1
            turn_id = "turn-" + str(turn)
            params = message["params"]
            text = params["input"][0]["text"]
            if mode == "crash":
                return
            if mode == "timeout":
                continue
            if mode == "request":
                send({"id": "unexpected-request", "method": "item/commandExecution/requestApproval", "params": {}})
                continue
            # Deliberately interleave a notification before the RPC response.
            notify("item/started", turn_id, item={"type": "userMessage", "id": "user"})
            send({"id": request_id, "result": {"turn": {"id": turn_id}}})
            if mode in ('inspect', 'inspect-unknown', 'inspect-wrong-turn'):
                pending_turn = turn_id
                tool = 'unknown_tool' if mode == 'inspect-unknown' else 'debugger_partition'
                notify('item/started', turn_id, item={'type': 'dynamicToolCall', 'id': 'inspection', 'tool': tool})
                send({'id': 'inspection-request', 'method': 'item/tool/call', 'params': {
                    'threadId': 'synthetic-thread', 'turnId': 'other-turn' if mode == 'inspect-wrong-turn' else turn_id,
                    'callId': 'inspection', 'tool': tool,
                    'arguments': {'parts': ['left', 'right'], 'universe_size': 80},
                }})
                continue
            if mode == "tool":
                notify("item/started", turn_id, item={"type": "commandExecution", "id": "action"})
                continue
            if mode == "fail":
                notify("turn/completed", turn_id, turn={"id": turn_id, "status": "failed", "error": "synthetic failure"})
                continue
            answer = f"Synthetic answer {turn}: "
            if "QUESTION:\nslow" in text:
                # Wait on input rather than sleeping; cancellation closes the process.
                notify("item/agentMessage/delta", turn_id, itemId="answer", delta="Waiting for cancellation")
                continue
            snapshot = text.split("CURRENT DEBUGGER SNAPSHOT:\n", 1)[1].split("\nQUESTION:\n", 1)[0]
            payload = json.loads(snapshot)
            if mode == "entry-script":
                answer += "entry_script=" + json.dumps(payload.get("entry_script"))
            elif mode == "project-context":
                answer += "project_context=" + json.dumps(payload.get("project_context"))
            else:
                local_values = payload.get("locals", {})
                answer += "subtotal=" + local_values.get("subtotal", {}).get("summary", "not available")
            deltas = (answer[:10], "\x1b[", "31m", answer[10:], "\x1b[0", "m") if mode == "ansi" else (answer[:10], answer[10:])
            for delta in deltas:
                notify("item/agentMessage/delta", turn_id, itemId="answer", delta=delta)
            notify("item/completed", turn_id, item={"type": "agentMessage", "id": "answer", "text": answer})
            notify("turn/completed", turn_id, turn={"id": turn_id, "status": "completed"})
        elif method is None and request_id == 'inspection-request':
            result = message['result']
            answer = result['contentItems'][0]['text']
            notify('item/completed', pending_turn, item={'type': 'dynamicToolCall', 'id': 'inspection', 'tool': 'debugger_partition'})
            notify('item/agentMessage/delta', pending_turn, itemId='answer', delta='Partition evidence: ' + answer)
            notify('turn/completed', pending_turn, turn={'id': pending_turn, 'status': 'completed'})


def send(message):
    print(json.dumps(message), flush=True)


def notify(method, turn_id, **params):
    send({"method": method, "params": {"threadId": "synthetic-thread", "turnId": turn_id, **params}})


if __name__ == "__main__":
    main()
