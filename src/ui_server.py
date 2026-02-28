"""Minimal HTTP server for the browser chat UI. Serves a single HTML page and proxies chat to the LiteLLM proxy."""

import json
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, Dict, List, Optional


# Human-readable names for Lakera violation types (match src.client.GuardrailViolationError.VIOLATION_NAMES)
VIOLATION_NAMES: Dict[str, str] = {
    "moderated_content/crime": "Crime-related content",
    "moderated_content/hate": "Hate speech",
    "moderated_content/profanity": "Profanity",
    "moderated_content/sexual": "Sexual content",
    "moderated_content/violence": "Violence",
    "moderated_content/weapons": "Weapons",
    "pii/address": "Personal address",
    "pii/credit_card": "Credit card number",
    "pii/email": "Email address",
    "pii/iban_code": "IBAN code",
    "pii/ip_address": "IP address",
    "pii/name": "Personal name",
    "pii/phone_number": "Phone number",
    "pii/us_social_security_number": "Social Security Number",
    "prompt_attack": "Prompt injection attack",
    "jailbreak": "Jailbreak attempt",
    "prompt_injection": "Prompt injection",
    "unknown_links": "Unknown links",
}


def _format_violation(violation_type: str) -> str:
    if violation_type in VIOLATION_NAMES:
        return VIOLATION_NAMES[violation_type]
    return violation_type.replace("_", " ").replace("/", " - ").title()


def _extract_violations_from_error(error_data: Dict[str, Any]) -> List[str]:
    """Extract violation types from proxy error JSON (same logic as ProxyClient)."""
    violations: List[str] = []

    if "lakera_guardrail_response" in error_data:
        lakera = error_data.get("lakera_guardrail_response", {})
        for detector in lakera.get("breakdown", []):
            if detector.get("detected", False):
                violations.append(detector.get("detector_type", "unknown"))
        return violations

    if "error" not in error_data:
        return violations

    error_obj = error_data.get("error", {})
    if not isinstance(error_obj, dict):
        return violations

    error_msg = error_obj.get("message", "")
    if isinstance(error_msg, str):
        try:
            parsed = json.loads(error_msg)
        except (json.JSONDecodeError, TypeError):
            try:
                parsed = __import__("ast").literal_eval(error_msg)
            except (ValueError, SyntaxError):
                parsed = None
        if isinstance(parsed, dict) and "lakera_guardrail_response" in parsed:
            lakera = parsed.get("lakera_guardrail_response", {})
            for detector in lakera.get("breakdown", []):
                if detector.get("detected", False):
                    violations.append(detector.get("detector_type", "unknown"))
            return violations

    lakera = error_obj.get("lakera_ai_response", {})
    if lakera:
        results = lakera.get("results", [])
        if results and results[0].get("flagged"):
            categories = results[0].get("categories", {})
            violations = [c for c, f in categories.items() if f]
    return violations


CHAT_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>LiteLLM Chat</title>
  <style>
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
      background: #0d1117;
      color: #e6edf3;
      height: 100vh;
      display: flex;
      flex-direction: column;
    }
    h1 {
      margin: 0;
      padding: 12px 16px;
      font-size: 1rem;
      font-weight: 600;
      border-bottom: 1px solid #21262d;
      flex-shrink: 0;
    }
    #messages {
      flex: 1;
      overflow-y: auto;
      padding: 16px;
      display: flex;
      flex-direction: column;
      gap: 16px;
    }
    .msg { max-width: 85%; }
    .msg.user { align-self: flex-end; }
    .msg.assistant { align-self: flex-start; }
    .msg .role {
      font-size: 0.75rem;
      color: #8b949e;
      margin-bottom: 4px;
    }
    .msg .content {
      padding: 10px 14px;
      border-radius: 12px;
      white-space: pre-wrap;
      word-break: break-word;
    }
    .msg.user .content { background: #238636; color: #fff; }
    .msg.assistant .content { background: #21262d; border: 1px solid #30363d; }
    .msg.error .content { background: #3d1f1f; border: 1px solid #da3636; color: #f85149; }
    #input-area {
      padding: 16px;
      border-top: 1px solid #21262d;
      flex-shrink: 0;
    }
    #input-form {
      display: flex;
      gap: 8px;
      max-width: 800px;
      margin: 0 auto;
    }
    #input-form textarea {
      flex: 1;
      min-height: 44px;
      max-height: 200px;
      padding: 10px 14px;
      border: 1px solid #30363d;
      border-radius: 8px;
      background: #0d1117;
      color: #e6edf3;
      font: inherit;
      resize: none;
    }
    #input-form textarea:focus {
      outline: none;
      border-color: #58a6ff;
    }
    #input-form button {
      padding: 10px 20px;
      border: none;
      border-radius: 8px;
      background: #238636;
      color: #fff;
      font-weight: 500;
      cursor: pointer;
    }
    #input-form button:hover { background: #2ea043; }
    #input-form button:disabled { opacity: 0.6; cursor: not-allowed; }
  </style>
</head>
<body>
  <h1>LiteLLM Chat (Lakera guardrails)</h1>
  <div id="messages"></div>
  <div id="input-area">
    <form id="input-form">
      <textarea id="user-input" placeholder="Type a message..." rows="1"></textarea>
      <button type="submit" id="send-btn">Send</button>
    </form>
  </div>
  <script>
    const messagesEl = document.getElementById('messages');
    const form = document.getElementById('input-form');
    const input = document.getElementById('user-input');
    const sendBtn = document.getElementById('send-btn');

    let config = { model: 'gpt-3.5-turbo', guardrails: ['lakera-guard'] };
    let conversation = [];

    const violationNames = """ + json.dumps(VIOLATION_NAMES) + """;

    function formatViolation(type) {
      return violationNames[type] || type.replace(/_/g, ' ').replace(/\\//g, ' - ').replace(/\\b\\w/g, c => c.toUpperCase());
    }

    function appendMessage(role, content, isError) {
      const div = document.createElement('div');
      div.className = 'msg ' + (isError ? 'error' : role);
      div.innerHTML = '<div class="role">' + (role === 'user' ? 'You' : (isError ? 'Error' : 'Assistant')) + '</div><div class="content"></div>';
      div.querySelector('.content').textContent = content;
      messagesEl.appendChild(div);
      messagesEl.scrollTop = messagesEl.scrollHeight;
    }

    async function loadConfig() {
      try {
        const r = await fetch('/api/config');
        if (r.ok) config = await r.json();
      } catch (_) {}
    }

    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        form.requestSubmit();
      }
    });

    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const text = input.value.trim();
      if (!text) return;
      input.value = '';
      sendBtn.disabled = true;

      conversation.push({ role: 'user', content: text });
      appendMessage('user', text, false);

      try {
        const res = await fetch('/api/chat', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            model: config.model,
            messages: conversation,
            guardrails: config.guardrails
          })
        });
        const data = await res.json().catch(() => ({}));

        if (res.ok) {
          const content = (data.choices && data.choices[0] && data.choices[0].message && data.choices[0].message.content) || '';
          conversation.push({ role: 'assistant', content });
          appendMessage('assistant', content, false);
        } else {
          let payload = data;
          if (data.detail !== undefined) {
            if (typeof data.detail === 'object' && data.detail !== null) {
              payload = data.detail;
            } else if (typeof data.detail === 'string') {
              try { payload = JSON.parse(data.detail); } catch (_) {}
            }
          }
          let violations = [];
          const lakera = payload && payload.lakera_guardrail_response;
          if (lakera && Array.isArray(lakera.breakdown)) {
            const seen = new Set();
            lakera.breakdown.forEach(d => {
              if (d.detected && d.detector_type && !seen.has(d.detector_type)) {
                seen.add(d.detector_type);
                violations.push(d.detector_type);
              }
            });
          }
          let msg;
          if (violations.length) {
            const lines = [
              'LiteLLM has flagged this message due to policy violations',
              '',
              'Detected policy violations:',
              ...violations.map(v => '  • ' + formatViolation(v)),
              '',
              'Please revise your message to comply with the content safety policy.'
            ];
            msg = lines.join('\\n');
          } else {
            const err = payload.error;
            const errStr = typeof err === 'string' ? err : '';
            if (errStr.length > 0 && !(errStr.trim().startsWith('{') || (errStr.length > 200))) {
              msg = errStr;
            } else {
              msg = 'Content blocked. Please revise your message to comply with the content safety policy.';
            }
          }
          appendMessage('assistant', msg, true);
        }
      } catch (err) {
        appendMessage('assistant', 'Network error: ' + err.message, true);
      }
      sendBtn.disabled = false;
    });
    loadConfig();
  </script>
</body>
</html>
"""


def _normalize_guardrail_error_body(resp_body: str, reason: Optional[str] = None) -> Dict[str, Any]:
    """Parse proxy error body (JSON or Python repr) and return a single shape for the client."""
    inner: Optional[Dict[str, Any]] = None
    safe_fallback = "Violated guardrail policy"

    def try_parse(s: str) -> Optional[Dict[str, Any]]:
        try:
            return json.loads(s)
        except json.JSONDecodeError:
            pass
        try:
            return __import__("ast").literal_eval(s)
        except (ValueError, SyntaxError):
            pass
        return None

    try:
        data = json.loads(resp_body)
        if isinstance(data, dict):
            detail = data.get("detail")
            if isinstance(detail, dict):
                inner = detail
            elif isinstance(detail, str):
                inner = try_parse(detail)
            if inner is None:
                inner = data
    except json.JSONDecodeError:
        inner = try_parse(resp_body)

    if not isinstance(inner, dict):
        return {"error": safe_fallback}

    err_msg = inner.get("error")
    if isinstance(err_msg, dict):
        err_msg = err_msg.get("message", safe_fallback)
    if not isinstance(err_msg, str):
        err_msg = safe_fallback
    if len(err_msg) > 200 or err_msg.strip().startswith("{"):
        err_msg = safe_fallback
    lakera = inner.get("lakera_guardrail_response")
    if not isinstance(lakera, dict):
        return {"error": err_msg}
    return {"error": err_msg, "lakera_guardrail_response": lakera}


class UIHandler(BaseHTTPRequestHandler):
    """Serves the chat UI and proxies /api/chat to the LiteLLM proxy."""

    def log_message(self, format: str, *args: Any) -> None:
        """Suppress default request logging to keep console minimal."""
        pass

    def _normalize_guardrail_error(self, resp_body: str, reason: Optional[str] = None) -> Dict[str, Any]:
        return _normalize_guardrail_error_body(resp_body, reason)

    def _server_config(self) -> Dict[str, Any]:
        config = getattr(self.server, "ui_config", {})
        return {
            "proxy_url": config.get("proxy_url", "http://localhost:4000"),
            "model": config.get("model", "gpt-3.5-turbo"),
            "guardrails": config.get("guardrails", ["lakera-guard"]),
            "api_key": config.get("api_key", "dummy-key"),
        }

    def _send_json(self, data: Any, status: int = 200) -> None:
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html: str, status: int = 200) -> None:
        body = html.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_error_response(self, status: int, message: str) -> None:
        self._send_json({"error": {"message": message}}, status)

    def do_GET(self) -> None:
        if self.path == "/" or self.path == "/index.html":
            self._send_html(CHAT_HTML)
            return
        if self.path == "/api/config":
            cfg = self._server_config()
            self._send_json({
                "model": cfg["model"],
                "guardrails": cfg["guardrails"],
            })
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:
        if self.path != "/api/chat":
            self.send_response(404)
            self.end_headers()
            return

        content_length = int(self.headers.get("Content-Length", 0))
        if content_length <= 0:
            self._send_error_response(400, "Missing body")
            return

        try:
            body = self.rfile.read(content_length)
            payload = json.loads(body.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            self._send_error_response(400, str(e))
            return

        model = payload.get("model") or self._server_config()["model"]
        messages = payload.get("messages")
        guardrails = payload.get("guardrails", self._server_config()["guardrails"])
        if not isinstance(messages, list):
            self._send_error_response(400, "messages must be an array")
            return

        cfg = self._server_config()
        proxy_url = cfg["proxy_url"].rstrip("/")
        chat_url = f"{proxy_url}/v1/chat/completions"
        req_payload = {
            "model": model,
            "messages": messages,
            "stream": False,
        }
        if guardrails:
            req_payload["guardrails"] = guardrails

        req = urllib.request.Request(
            chat_url,
            data=json.dumps(req_payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {cfg['api_key']}",
            },
            method="POST",
        )

        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                resp_body = resp.read().decode("utf-8")
                status = resp.status
                try:
                    data = json.loads(resp_body)
                except json.JSONDecodeError:
                    data = {"raw": resp_body}
                if status == 200 and isinstance(data, dict) and "lakera_guardrail_response" in data and "choices" not in data:
                    error_data = _normalize_guardrail_error_body(resp_body, None)
                    self._send_json(error_data, 400)
                else:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(resp_body.encode("utf-8"))))
                    self.end_headers()
                    self.wfile.write(resp_body.encode("utf-8"))
        except urllib.error.HTTPError as e:
            resp_body = e.read().decode("utf-8")
            self.send_response(e.code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(resp_body.encode("utf-8"))))
            self.end_headers()
            self.wfile.write(resp_body.encode("utf-8"))
        except urllib.error.URLError as e:
            self._send_error_response(502, str(e.reason))
        except OSError as e:
            self._send_error_response(502, str(e))


def run_ui_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    proxy_url: str = "http://localhost:4000",
    model: str = "gpt-3.5-turbo",
    guardrails: Optional[List[str]] = None,
    api_key: str = "dummy-key",
) -> HTTPServer:
    """Start the UI HTTP server. Caller should call server.serve_forever()."""
    if guardrails is None:
        guardrails = ["lakera-guard"]

    class ConfigurableHandler(UIHandler):
        pass

    server = HTTPServer((host, port), ConfigurableHandler)
    server.ui_config = {
        "proxy_url": proxy_url,
        "model": model,
        "guardrails": guardrails,
        "api_key": api_key,
    }
    return server
