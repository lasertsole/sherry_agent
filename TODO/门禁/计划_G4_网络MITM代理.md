# G4 — 网络 MITM 代理

> 优先级: P1 | 依赖: G5(bwrap --unshare-net 提供命名空间)

---

## Before(现状)

### 当前代码

**`agent/tools/web/web_fetch.py:28,193`** — SSRF 检查:
```python
from pub.func.validator import is_public_url
# ...
if not is_public_url(url):
    # 拒绝私网地址
```

**`agent/tools/web/web_fetch.py:103`** — 私网检测:
```python
return address.is_private or address.is_loopback or address.is_link_local
```

**`server/trigger/rate_limit.py`** — 57 行 WS rate limiter。

### 当前行为

1. **只检查目标 URL 是否私网**: `is_public_url()` DNS pinning 后检查 `is_private/is_loopback/is_link_local`。无出站流量拦截
2. **无 MITM 代理**: 工具(httpx)直连目标,请求体/headers 不经代理
3. **无凭证经纪**: 工具自己持有 API key,在请求中明文发送
4. **无域名策略**: 只有 allow(public)/deny(private),无 per-domain allow/deny/ask 规则
5. **无用户态 TCP relay**: 无命名空间内网络隔离
6. **无请求取消**: turn 中断时在途 HTTP 请求不被取消
7. **无秘密替换**: 出站请求体中的 token/key 不被脱敏(redaction 中间件只脱敏结果,不脱敏请求)

---

## After(目标态)

### 新增文件

```
agent/security/network_proxy/
  ├─ __init__.py
  ├─ proxy.py              ← HTTP/TLS MITM 代理
  ├─ tcp_relay.py          ← 用户态 TCP relay(命名空间内)
  ├─ managed_dns.py        ← 用户态 DNS 解析 + 策略前置
  ├─ connect_policy.py     ← 域名 allow/deny/ask 策略
  ├─ domain_matcher.py     ← 域名匹配(精确/prefix/glob)
  ├─ credential_broker.py  ← 凭证经纪(AWS sigv4 + JWT)
  ├─ secret_scrubber.py    ← 出站请求体脱敏
  ├─ cancellation.py       ← 请求取消/断开
  ├─ socks5_upstream.py    ← SOCKS5 上游
  ├─ relay_lifecycle.py    ← relay 生命周期(启动/健康检查/关闭)
  └─ relay_routing.py      ← 域名→上游映射
```

### 修改文件

- `agent/tools/web/web_fetch.py` — httpx client 经本地代理
- `agent/tools/web/web_search.py` — 同上
- `agent/tools/mcp_plugin.py` — MCP client HTTP 经代理
- `config/features/infra_side/network_proxy.py` — 新建配置

---

## 详细设计

### 1. ConnectPolicy(connect_policy.py)

```python
# agent/security/network_proxy/connect_policy.py

from __future__ import annotations
from dataclasses import dataclass, field
from enum import StrEnum

class NetworkDecision(StrEnum):
    ALLOW = "allow"
    DENY = "deny"
    ASK = "ask"

@dataclass(frozen=True)
class DomainRule:
    pattern: str          # 域名模式(精确/prefix:*/glob)
    decision: NetworkDecision
    rationale: str = ""

@dataclass
class ConnectPolicy:
    rules: list[DomainRule] = field(default_factory=list)
    default: NetworkDecision = NetworkDecision.ALLOW

    def check(self, host: str) -> NetworkDecision:
        from .domain_matcher import match_domain
        for rule in self.rules:
            if match_domain(rule.pattern, host):
                return rule.decision
        return self.default
```

### 2. domain_matcher.py

```python
# agent/security/network_proxy/domain_matcher.py

import fnmatch

def match_domain(pattern: str, host: str) -> bool:
    """域名匹配(精确/prefix:*/glob)。

    - "example.com" → 精确匹配
    - "example.com:*" → 前缀匹配(子域名)
    - "*.example.com" → glob 匹配
    - "*" → 通配所有
    """
    if pattern == "*":
        return True
    if pattern.endswith(":*"):
        prefix = pattern[:-2]
        return host == prefix or host.endswith("." + prefix)
    if "*" in pattern or "?" in pattern:
        return fnmatch.fnmatch(host, pattern)
    return host == pattern
```

### 3. CredentialBroker(credential_broker.py)

```python
# agent/security/network_proxy/credential_broker.py

from __future__ import annotations
from dataclasses import dataclass
from typing import Any

@dataclass
class CredentialGrant:
    """代理注入的凭证(工具不接触明文)。"""
    header_name: str         # "Authorization" / "X-Amz-Security-Token"
    header_value: str        # "Bearer eyJ..." / "AWS4-HMAC-SHA256 ..."
    expires_at: float | None = None

class CredentialBroker:
    """凭证经纪:代理自动注入凭证,工具不持有明文。"""

    def __init__(self):
        self._providers: dict[str, "CredentialProvider"] = {}

    def register_provider(self, scheme: str, provider: "CredentialProvider") -> None:
        """注册凭证提供者(aws_sigv4 / jwt_grant / bearer)。"""
        self._providers[scheme] = provider

    def grant(self, host: str, method: str, path: str, headers: dict,
              body: bytes | None) -> CredentialGrant | None:
        """为请求获取凭证。"""
        for scheme, provider in self._providers.items():
            grant = provider.grant(host, method, path, headers, body)
            if grant:
                return grant
        return None

class CredentialProvider:
    """凭证提供者接口。"""
    def grant(self, host: str, method: str, path: str,
              headers: dict, body: bytes | None) -> CredentialGrant | None: ...

class AwsSigv4Provider(CredentialProvider):
    """AWS sigv4 签名注入。"""
    def __init__(self, access_key: str, secret_key: str, region: str, service: str):
        self._access_key = access_key
        self._secret_key = secret_key
        self._region = region
        self._service = service

    def grant(self, host, method, path, headers, body):
        # 计算 sigv4 签名
        from pub.func.crypto import aws_sigv4_sign
        auth_header = aws_sigv4_sign(
            method=method, path=path, host=host,
            access_key=self._access_key, secret_key=self._secret_key,
            region=self._region, service=self._service,
            body=body or b"", headers=headers)
        return CredentialGrant(header_name="Authorization", header_value=auth_header)

class JwtGrantProvider(CredentialProvider):
    """JWT grant 注入。"""
    def __init__(self, token: str, header_name: str = "Authorization"):
        self._token = token
        self._header_name = header_name

    def grant(self, host, method, path, headers, body):
        return CredentialGrant(header_name=self._header_name,
                              header_value=f"Bearer {self._token}")
```

### 4. SecretScrubber(secret_scrubber.py)

```python
# agent/security/network_proxy/secret_scrubber.py

import re

SECRET_PATTERNS = [
    re.compile(rb"(?i)(api[_-]?key|token|secret|password|authorization)\s*[=:]\s*\S+"),
    re.compile(rb"Bearer\s+[A-Za-z0-9\-._~+/]+=*"),
    re.compile(rb"AKIA[0-9A-Z]{16}"),               # AWS access key
    re.compile(rb"-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----"),
]

def scrub_body(body: bytes) -> bytes:
    """出站请求体脱敏:匹配 SECRET_PATTERNS 的替换为 <REDACTED>。"""
    scrubbed = body
    for pattern in SECRET_PATTERNS:
        scrubbed = pattern.sub(b"<REDACTED>", scrubbed)
    return scrubbed

def scrub_headers(headers: dict[str, str]) -> dict[str, str]:
    """出站 headers 脱敏(Authorization 留给 credential_broker 注入)。"""
    return {k: v for k, v in headers.items()
            if k.lower() not in ("authorization", "x-api-key", "cookie")}
```

### 5. ManagedDNS(managed_dns.py)

```python
# agent/security/network_proxy/managed_dns.py

from __future__ import annotations
import socket
from dataclasses import dataclass

@dataclass
class DnsResult:
    address: str | None
    denied: bool = False
    reason: str = ""

class ManagedDNS:
    """用户态 DNS 解析 + 策略前置检查。

    在命名空间内(无内核网络栈)代理 DNS 解析:
    1. 先查 ConnectPolicy.check(host) → DENY → 拒绝
    2. 再查 is_public_url(host) → 私网 → 拒绝
    3. 再做 DNS 解析(socket.getaddrinfo)
    4. 解析后再校验 IP 是否私网(DNS rebinding 防护)
    """

    def __init__(self, policy: "ConnectPolicy"):
        self._policy = policy
        self._cache: dict[str, DnsResult] = {}

    def resolve(self, host: str) -> DnsResult:
        # 缓存
        if host in self._cache:
            return self._cache[host]

        # 1. 域名策略
        decision = self._policy.check(host)
        if decision == "deny":
            result = DnsResult(None, denied=True, reason=f"domain policy denied: {host}")
            self._cache[host] = result
            return result

        # 2. DNS 解析
        try:
            infos = socket.getaddrinfo(host, None)
            addr = infos[0][4][0]
        except socket.gaierror:
            result = DnsResult(None, denied=True, reason=f"DNS resolve failed: {host}")
            self._cache[host] = result
            return result

        # 3. IP 私网检查(DNS rebinding 防护)
        ip = __import__("ipaddress").ip_address(addr)
        if ip.is_private or ip.is_loopback or ip.is_link_local:
            result = DnsResult(None, denied=True,
                             reason=f"resolved to private IP: {host} -> {addr}")
            self._cache[host] = result
            return result

        result = DnsResult(addr)
        self._cache[host] = result
        return result
```

### 6. TcpRelay(tcp_relay.py)

```python
# agent/security/network_proxy/tcp_relay.py

import asyncio

class TcpRelay:
    """用户态 TCP relay(命名空间内)。

    在 bwrap --unshare-net 命名空间内,工具无法直连外部。
    relay 通过 socket pair(主进程↔命名空间)转发流量。
    """

    def __init__(self, dns: ManagedDNS, policy: ConnectPolicy,
                 broker: CredentialBroker, listen_port: int = 0):
        self._dns = dns
        self._policy = policy
        self._broker = broker
        self._listen_port = listen_port
        self._server: asyncio.AbstractServer | None = None
        self._active: set[asyncio.Task] = set()

    async def start(self) -> int:
        """启动 relay 监听,返回实际端口。"""
        self._server = await asyncio.start_server(
            self._handle_connection, "127.0.0.1", self._listen_port)
        return self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        """关闭 relay + 取消所有在途连接。"""
        if self._server:
            self._server.close()
            await self._server.wait_closed()
        for task in self._active:
            task.cancel()

    async def _handle_connection(self, reader, writer) -> None:
        """处理一个 TCP 连接:解析 HTTP → 策略 → 凭证 → 转发。"""
        try:
            # 解析 HTTP 请求(method/path/host/headers/body)
            request = await self._parse_http_request(reader)
            # DNS + 策略
            dns_result = self._dns.resolve(request.host)
            if dns_result.denied:
                await self._send_deny(writer, dns_result.reason)
                return
            # 凭证注入
            grant = self._broker.grant(request.host, request.method, request.path,
                                       request.headers, request.body)
            if grant:
                request.headers[grant.header_name] = grant.header_value
            # 秘密脱敏
            request.body = scrub_body(request.body)
            request.headers = scrub_headers(request.headers)
            # 转发到上游
            await self._relay_to_upstream(reader, writer, request, dns_result.address)
        except asyncio.CancelledError:
            pass
        finally:
            writer.close()
```

### 7. Cancellation(cancellation.py)

```python
# agent/security/network_proxy/cancellation.py

import asyncio

class RequestCanceller:
    """请求取消管理(turn 中断时取消在途请求)。"""

    def __init__(self):
        self._active: dict[str, asyncio.Task] = {}  # request_id → task

    def track(self, request_id: str, task: asyncio.Task) -> None:
        self._active[request_id] = task

    def cancel(self, request_id: str) -> None:
        task = self._active.pop(request_id, None)
        if task:
            task.cancel()

    def cancel_all(self) -> int:
        """取消所有在途请求(turn 中断时调用)。"""
        count = len(self._active)
        for task in self._active.values():
            task.cancel()
        self._active.clear()
        return count
```

### 8. config(features/infra_side/network_proxy.py)

```python
class NetworkProxyConfig(TypedDict, total=False):
    enabled: bool
    listen_port: int               # 0=自动分配
    default_decision: str          # "allow" / "deny" / "ask"
    domain_rules: list[dict]       # [{"pattern": ..., "decision": ...}]
    credential_brokers: list[dict] # [{"scheme": "aws_sigv4", "config": {...}}]
    scrub_enabled: bool
    socks5_upstream: str | None    # socks5://host:port
    dns_cache_ttl: int             # 秒

NETWORK_PROXY: NetworkProxyConfig = {
    "enabled": False,
    "listen_port": 0,
    "default_decision": "allow",
    "domain_rules": [],
    "credential_brokers": [],
    "scrub_enabled": True,
    "socks5_upstream": None,
    "dns_cache_ttl": 300,
}
```

### 9. 接入点(web_fetch.py 修改)

```python
# agent/tools/web/web_fetch.py — httpx client 经代理

def _build_client() -> httpx.AsyncClient:
    from config.features.infra_side.network_proxy import NETWORK_PROXY
    if NETWORK_PROXY.get("enabled"):
        port = _get_or_start_relay()
        return httpx.AsyncClient(proxy=f"http://127.0.0.1:{port}")
    return httpx.AsyncClient()  # 未启用 → 直连(现有行为)
```

---

## 实现步骤

- [ ] Step 1: `connect_policy.py` + `domain_matcher.py` — 域名策略 + 匹配
- [ ] Step 2: `secret_scrubber.py` — 请求体/headers 脱敏
- [ ] Step 3: `credential_broker.py` — AwsSigv4Provider + JwtGrantProvider + 注册机制
- [ ] Step 4: `managed_dns.py` — DNS 解析 + 策略前置 + 私网检查 + DNS rebinding 防护 + 缓存
- [ ] Step 5: `tcp_relay.py` — TCP relay(asyncio start_server + HTTP 解析 + 转发)
- [ ] Step 6: `cancellation.py` — 请求取消(track/cancel/cancel_all)
- [ ] Step 7: `socks5_upstream.py` — SOCKS5 上游连接
- [ ] Step 8: `relay_lifecycle.py` — relay 启动/健康检查/关闭
- [ ] Step 9: `relay_routing.py` — 域名→上游映射
- [ ] Step 10: `web_fetch.py` / `web_search.py` / `mcp_plugin.py` — httpx 经代理
- [ ] Step 11: `config/features/infra_side/network_proxy.py` — TypedDict + 注册
- [ ] Step 12: 接入 HITL turn 中断 → `canceller.cancel_all()`

---

## 测试

- [ ] `test_domain_matcher.py`: 精确/prefix:*/glob/* 匹配
- [ ] `test_connect_policy.py`: allow/deny/ask;规则优先级;默认
- [ ] `test_secret_scrubber.py`: API key/Bearer/AWS key/private key 替换;Authorization header 剥离
- [ ] `test_credential_broker.py`: sigv4 签名注入;JWT grant;无 provider → None
- [ ] `test_managed_dns.py`: 策略拒绝;私网拒绝;DNS rebinding;缓存命中;解析失败
- [ ] `test_tcp_relay.py`: HTTP 请求经 relay;DENY → 403;凭证注入到上游;body 脱敏
- [ ] `test_cancellation.py`: track/cancel;cancel_all 取消在途
- [ ] `test_relay_lifecycle.py`: start 返回端口;stop 取消所有连接
- [ ] 集成: web_fetch 经 relay → 策略拒绝域名返回 403;允许域名正常;凭证注入
- [ ] FSM: host × policy × credential_needed × dns_result × expected
