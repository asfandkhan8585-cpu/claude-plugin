#!/usr/bin/env bash
# Two-call upload test against a deployed DocLite. Usage: scripts/curl_test.sh https://host/mcp ACCESS_TOKEN file.pdf
# The test account must have file transfers on (see README); use made-up files only.
set -euo pipefail
URL=$1 TOKEN=$2 FILE=$3
SIZE=$(wc -c <"$FILE" | tr -d ' ')
DIGEST=$(openssl dgst -sha256 -binary "$FILE" | openssl base64 -A | tr '+/' '-_' | tr -d '=')
META='{"io.modelcontextprotocol/protocolVersion":"2026-07-28","io.modelcontextprotocol/clientInfo":{"name":"curl","version":"1"},"io.modelcontextprotocol/clientCapabilities":{"extensions":{"io.modelcontextprotocol/files":{"upload":{}}}}}'
ARGS='{"file":{"id":"file-1","name":"'"$(basename "$FILE")"'","mimeType":"application/pdf","size":'"$SIZE"',"digest":{"algorithm":"sha-256","value":"'"$DIGEST"'"}}}'
call() { # $1 = extra params JSON fragment, $2 = id
  curl -sS --max-time 80 -X POST "$URL" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
    -H 'Accept: application/json, text/event-stream' -H 'MCP-Protocol-Version: 2026-07-28' \
    -H 'Mcp-Method: tools/call' -H 'Mcp-Name: convert_document' \
    -d '{"jsonrpc":"2.0","id":'"$2"',"method":"tools/call","params":{"name":"convert_document","arguments":'"$ARGS"$1',"_meta":'"$META"'}}'
}
echo "== first call (expect resultType upload_required)"
R1=$(call "" 1); echo "$R1" | python -c 'import sys,json; r=json.load(sys.stdin)["result"]; print(r["resultType"], list(r["uploads"][0]))'
read -r PUT_URL STATE < <(echo "$R1" | python -c 'import sys,json; r=json.load(sys.stdin)["result"]; print(r["uploads"][0]["url"], r["requestState"])')
mapfile -t HDRS < <(echo "$R1" | python -c 'import sys,json; [print("-H\n%s: %s" % kv) for kv in json.load(sys.stdin)["result"]["uploads"][0]["headers"].items()]')
echo "== PUT the file (expect 200)"
curl -sS --max-time 80 -o /dev/null -w '%{http_code}\n' -X PUT "${HDRS[@]}" --data-binary "@$FILE" "$PUT_URL"
echo "== second call (expect Markdown)"
call ',"requestState":"'"$STATE"'"' 2 | python -c 'import sys,json; r=json.load(sys.stdin); print(r.get("result",{}).get("content",[{}])[0].get("text", r)[:600])'
echo "== repeated second call (expect error -32602)"
call ',"requestState":"'"$STATE"'"' 3 | python -c 'import sys,json; print(json.load(sys.stdin).get("error"))'
echo "== without the upload capability (expect HTTP 400, code -32021)"
curl -sS -o /dev/null -w '%{http_code}\n' -X POST "$URL" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' -H 'MCP-Protocol-Version: 2026-07-28' -H 'Mcp-Method: tools/call' -H 'Mcp-Name: convert_document' \
  -d '{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"convert_document","arguments":'"$ARGS"',"_meta":{"io.modelcontextprotocol/protocolVersion":"2026-07-28","io.modelcontextprotocol/clientInfo":{"name":"curl","version":"1"},"io.modelcontextprotocol/clientCapabilities":{}}}}'
