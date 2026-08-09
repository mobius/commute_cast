from __future__ import annotations

import asyncio
import json
import logging
import uuid
from pathlib import Path
from typing import Any

import httpx

from .config import settings
from .db import now_iso, session


logger = logging.getLogger(__name__)

PHASE_PROGRESS = {
    "requested": 0,
    "validating": 10,
    "preparing": 22,
    "draining": 35,
    "stopping_old": 48,
    "starting_new": 63,
    "warming": 78,
    "switching_route": 92,
    "active": 100,
    "rolling_back": 88,
    "restored": 100,
    "failed": 100,
}

TERMINAL_OPERATION_STATUSES = {"active", "failed", "restored", "interrupted"}

DEFAULT_NODES: list[dict[str, Any]] = [
    {"id": "spark0", "name": "DGX Spark 0", "agent_url": "", "enabled": True},
    {"id": "spark1", "name": "DGX Spark 1", "agent_url": "", "enabled": True},
    {"id": "spark2", "name": "DGX Spark 2", "agent_url": "", "enabled": True},
]

DEFAULT_WORKINGSETS: list[dict[str, Any]] = [
    {
        "id": "deepseek-prod",
        "name": "DeepSeek Flash 生产组",
        "description": "当前 DeepSeek Flash 分布式服务，以及 Spark2 上的其他服务。",
        "mode": "all_nodes",
        "services": [
            {
                "id": "deepseek-flash",
                "name": "DeepSeek Flash",
                "kind": "llm",
                "engine": "existing",
                "model": "deepseek-v4-flash-0731",
                "nodes": ["spark0", "spark1"],
                "endpoint": "http://llm.local:8888/v1",
                "health_path": "/models",
            },
            {
                "id": "spark2-other-services",
                "name": "Spark2 其他服务",
                "kind": "other",
                "engine": "existing",
                "model": "configured-on-node",
                "nodes": ["spark2"],
                "endpoint": "",
            },
        ],
        "routes": {"llm": "deepseek-flash"},
    },
    {
        "id": "minimax-h3-local",
        "name": "MiniMax H3 本地三节点组",
        "description": "三台 DGX Spark 各运行一个 MiniMax H3 + Turbo LoRA 服务。",
        "mode": "all_nodes",
        "services": [
            {
                "id": "minimax-h3-spark0",
                "name": "MiniMax H3 · Spark0",
                "kind": "video",
                "engine": "sol-engine",
                "model": "MiniMax-H3",
                "lora": "minimax-h3-turbo",
                "nodes": ["spark0"],
                "port": 8890,
                "endpoint": "",
            },
            {
                "id": "minimax-h3-spark1",
                "name": "MiniMax H3 · Spark1",
                "kind": "video",
                "engine": "sol-engine",
                "model": "MiniMax-H3",
                "lora": "minimax-h3-turbo",
                "nodes": ["spark1"],
                "port": 8890,
                "endpoint": "",
            },
            {
                "id": "minimax-h3-spark2",
                "name": "MiniMax H3 · Spark2",
                "kind": "video",
                "engine": "sol-engine",
                "model": "MiniMax-H3",
                "lora": "minimax-h3-turbo",
                "nodes": ["spark2"],
                "port": 8890,
                "endpoint": "",
            },
        ],
        "routes": {"video": "minimax-h3-spark0"},
    },
]


class WorkingsetError(RuntimeError):
    """A safe, user-facing workingset operation error."""


class WorkingsetConflict(WorkingsetError):
    """Raised when another workingset operation already owns the cluster lock."""


def _list_or_empty(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _normalise_nodes(nodes: Any) -> list[dict[str, Any]]:
    if isinstance(nodes, dict):
        nodes = [dict(value, id=key) if isinstance(value, dict) else {"id": key} for key, value in nodes.items()]
    if not isinstance(nodes, list):
        raise WorkingsetError("workingsets config 的 nodes 必须是数组或对象")
    normalised = []
    for node in nodes:
        if not isinstance(node, dict) or not str(node.get("id", "")).strip():
            raise WorkingsetError("每个 node 必须包含 id")
        normalised.append(
            {
                **node,
                "id": str(node["id"]).strip(),
                "name": str(node.get("name") or node["id"]),
                "agent_url": str(node.get("agent_url") or "").rstrip("/"),
                "enabled": bool(node.get("enabled", True)),
            }
        )
    ids = [node["id"] for node in normalised]
    if len(ids) != len(set(ids)):
        raise WorkingsetError("nodes 中存在重复 id")
    return normalised


def _normalise_workingsets(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, dict):
        value = [dict(item, id=key) if isinstance(item, dict) else {"id": key} for key, item in value.items()]
    if not isinstance(value, list):
        raise WorkingsetError("workingsets config 的 workingsets 必须是数组或对象")
    normalised = []
    for item in value:
        if not isinstance(item, dict) or not str(item.get("id", "")).strip():
            raise WorkingsetError("每个 workingset 必须包含 id")
        services = []
        for service in _list_or_empty(item.get("services")):
            if not isinstance(service, dict) or not str(service.get("id", "")).strip():
                raise WorkingsetError(f"workingset {item['id']} 中每个 service 必须包含 id")
            nodes = service.get("nodes", service.get("node_id", service.get("placement", [])))
            service_nodes = [str(node).strip() for node in _list_or_empty(nodes) if str(node).strip()]
            services.append({**service, "id": str(service["id"]).strip(), "nodes": service_nodes})
        normalised.append(
            {
                **item,
                "id": str(item["id"]).strip(),
                "name": str(item.get("name") or item["id"]),
                "description": str(item.get("description") or ""),
                "mode": str(item.get("mode") or "all_nodes"),
                "services": services,
                "routes": item.get("routes") or {},
            }
        )
    ids = [item["id"] for item in normalised]
    if len(ids) != len(set(ids)):
        raise WorkingsetError("workingsets 中存在重复 id")
    return normalised


def load_configuration(settings_obj: Any | None = None) -> dict[str, list[dict[str, Any]]]:
    configured = settings_obj or settings
    config_path = getattr(configured, "workingsets_config_path", None)
    if config_path:
        path = Path(config_path)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise WorkingsetError(f"workingsets config 不存在: {path}") from exc
        except json.JSONDecodeError as exc:
            raise WorkingsetError(f"workingsets config 不是有效 JSON: {path}") from exc
        if not isinstance(raw, dict):
            raise WorkingsetError("workingsets config 顶层必须是对象")
        nodes = _normalise_nodes(raw.get("nodes", DEFAULT_NODES))
        workingsets = _normalise_workingsets(raw.get("workingsets", DEFAULT_WORKINGSETS))
    else:
        nodes = _normalise_nodes(DEFAULT_NODES)
        workingsets = _normalise_workingsets(DEFAULT_WORKINGSETS)
    return {"nodes": nodes, "workingsets": workingsets}


def _operation_row(conn: Any, operation_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM workingset_operations WHERE id = ?", (operation_id,)
    ).fetchone()
    if not row:
        return None
    events = conn.execute(
        """
        SELECT phase, status, message, created_at
        FROM workingset_operation_events
        WHERE operation_id = ?
        ORDER BY id
        """,
        (operation_id,),
    ).fetchall()
    row["events"] = events
    return row


def _runtime_row(conn: Any, default_active: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM workingset_runtime WHERE id = 1").fetchone()
    if row:
        return row
    now = now_iso()
    conn.execute(
        "INSERT INTO workingset_runtime(id, active_id, status, updated_at) VALUES(1, ?, 'idle', ?)",
        (default_active, now),
    )
    return conn.execute("SELECT * FROM workingset_runtime WHERE id = 1").fetchone()


class WorkingsetController:
    """Cluster-level workingset controller with explicit execution adapters.

    ``disabled`` is the production-safe default until real node-agent URLs and a
    gateway are configured. ``mock`` exercises the complete state machine without
    touching a machine. ``http`` talks only to the documented node-agent and
    gateway endpoints; it never accepts arbitrary commands from the browser.
    """

    def __init__(
        self,
        db_path: Path | None = None,
        settings_obj: Any | None = None,
        execution_mode: str | None = None,
        gateway_url: str | None = None,
        definitions: dict[str, list[dict[str, Any]]] | None = None,
    ) -> None:
        configured = settings_obj or settings
        self.db_path = db_path or getattr(configured, "database_path", None)
        self.execution_mode = (
            execution_mode or getattr(configured, "workingset_execution_mode", "disabled")
        ).strip().lower()
        self.gateway_url = (gateway_url if gateway_url is not None else getattr(configured, "workingset_gateway_url", "")).rstrip("/")
        self.agent_timeout = max(1.0, float(getattr(configured, "node_agent_timeout_seconds", 8.0)))
        self.settings_obj = configured
        self._lock = asyncio.Lock()
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        self._definitions_override = definitions

    @property
    def configuration(self) -> dict[str, list[dict[str, Any]]]:
        return self._definitions_override or load_configuration(self.settings_obj)

    def _default_active(self) -> str:
        return str(getattr(self.settings_obj, "workingset_active", "deepseek-prod"))

    def _find(self, workingset_id: str) -> dict[str, Any]:
        for item in self.configuration["workingsets"]:
            if item["id"] == workingset_id:
                return item
        raise WorkingsetError(f"未知 workingset: {workingset_id}")

    @staticmethod
    def _service_nodes(workingset: dict[str, Any]) -> list[str]:
        node_ids: list[str] = []
        for service in workingset.get("services", []):
            for node_id in service.get("nodes", []):
                if node_id not in node_ids:
                    node_ids.append(node_id)
        return node_ids

    def _decorate(self, workingset: dict[str, Any], active_id: str) -> dict[str, Any]:
        node_ids = self._service_nodes(workingset)
        return {
            **workingset,
            "active": workingset["id"] == active_id,
            "node_ids": node_ids,
            "node_count": len(node_ids),
            "service_count": len(workingset.get("services", [])),
        }

    def summary(self) -> dict[str, Any]:
        with session(self.db_path) as conn:
            runtime = _runtime_row(conn, self._default_active())
            latest = conn.execute(
                "SELECT id FROM workingset_operations ORDER BY created_at DESC LIMIT 1"
            ).fetchone()
        return {
            "active_id": runtime["active_id"],
            "previous_id": runtime["previous_id"],
            "status": runtime["status"],
            "operation_id": runtime["operation_id"] or (latest["id"] if latest else None),
            "execution_mode": self.execution_mode,
        }

    def list_workingsets(self) -> dict[str, Any]:
        summary = self.summary()
        return {
            **summary,
            "nodes": self.nodes(),
            "workingsets": [
                self._decorate(item, summary["active_id"])
                for item in self.configuration["workingsets"]
            ],
        }

    def get_workingset(self, workingset_id: str) -> dict[str, Any]:
        summary = self.summary()
        return self._decorate(self._find(workingset_id), summary["active_id"])

    def nodes(self) -> list[dict[str, Any]]:
        return [
            {
                **node,
                "status": self._node_config_status(node),
                "execution_mode": self.execution_mode,
            }
            for node in self.configuration["nodes"]
        ]

    def _node_config_status(self, node: dict[str, Any]) -> str:
        if not node.get("enabled", True):
            return "disabled"
        if self.execution_mode == "mock":
            return "ready"
        if self.execution_mode == "http" and node.get("agent_url"):
            return "configured"
        return "unconfigured"

    def _structure_checks(self, workingset: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
        known_nodes = {node["id"] for node in self.configuration["nodes"]}
        checks: list[dict[str, Any]] = []
        errors: list[str] = []
        for service in workingset.get("services", []):
            service_nodes = service.get("nodes", [])
            if not service_nodes:
                errors.append(f"服务 {service['id']} 没有 placement node")
                continue
            for node_id in service_nodes:
                if node_id not in known_nodes:
                    errors.append(f"服务 {service['id']} 引用了未知节点 {node_id}")
                else:
                    checks.append(
                        {
                            "type": "placement",
                            "service_id": service["id"],
                            "node_id": node_id,
                            "status": "ok",
                            "message": "placement 已声明",
                        }
                    )
            if service.get("kind") == "video" and not service.get("model"):
                errors.append(f"服务 {service['id']} 缺少 model")
        return checks, errors

    async def validate(self, workingset_id: str) -> dict[str, Any]:
        target = self._find(workingset_id)
        summary = self.summary()
        checks, errors = self._structure_checks(target)
        node_ids = self._service_nodes(target)
        configured_nodes = {node["id"]: node for node in self.configuration["nodes"]}

        for node_id in node_ids:
            node = configured_nodes.get(node_id)
            if not node:
                continue
            checks.append(await self._check_node(node))

        if self.execution_mode == "disabled":
            errors.append("执行器未配置：将 WORKINGSET_EXECUTION_MODE 设为 mock 或 http")
        elif self.execution_mode not in {"mock", "http"}:
            errors.append(f"不支持的执行模式: {self.execution_mode}")
        elif self.execution_mode == "http" and not self.gateway_url:
            errors.append("http 执行模式需要配置 WORKINGSET_GATEWAY_URL")

        failed_checks = [check for check in checks if check.get("status") == "error"]
        if failed_checks:
            errors.extend(check["message"] for check in failed_checks)

        return {
            "ok": not errors,
            "target_id": workingset_id,
            "active_id": summary["active_id"],
            "execution_mode": self.execution_mode,
            "checks": checks,
            "errors": list(dict.fromkeys(errors)),
            "warnings": [
                "当前只检查配置和 agent 健康；模型文件、LoRA 和 warm-up 会在切换阶段验证。"
            ],
        }

    async def _check_node(self, node: dict[str, Any]) -> dict[str, Any]:
        if not node.get("enabled", True):
            return {
                "type": "node",
                "node_id": node["id"],
                "status": "error",
                "message": "节点已禁用",
            }
        if self.execution_mode == "mock":
            return {
                "type": "node",
                "node_id": node["id"],
                "status": "ready",
                "message": "mock executor 已就绪",
            }
        if not node.get("agent_url"):
            return {
                "type": "node",
                "node_id": node["id"],
                "status": "error",
                "message": f"节点 {node['id']} 未配置 agent_url",
            }
        if self.execution_mode != "http":
            return {
                "type": "node",
                "node_id": node["id"],
                "status": "error",
                "message": f"节点 {node['id']} 的执行模式不可用",
            }
        try:
            async with httpx.AsyncClient(
                trust_env=False,
                timeout=httpx.Timeout(self.agent_timeout, connect=min(3.0, self.agent_timeout)),
            ) as client:
                response = await client.get(f"{node['agent_url']}/health")
                response.raise_for_status()
            return {
                "type": "node",
                "node_id": node["id"],
                "status": "ready",
                "message": "node agent 健康",
            }
        except httpx.HTTPError as exc:
            return {
                "type": "node",
                "node_id": node["id"],
                "status": "error",
                "message": f"节点 {node['id']} agent 不可达: {exc}",
            }

    def _create_operation(self, conn: Any, target_id: str, previous_id: str | None, action: str) -> str:
        operation_id = uuid.uuid4().hex
        now = now_iso()
        conn.execute(
            """
            INSERT INTO workingset_operations
              (id, target_id, previous_id, action, status, phase, progress, message, created_at, updated_at)
            VALUES (?, ?, ?, ?, 'queued', 'requested', 0, ?, ?, ?)
            """,
            (operation_id, target_id, previous_id, action, "等待执行器开始", now, now),
        )
        conn.execute(
            """
            INSERT INTO workingset_operation_events(operation_id, phase, status, message, created_at)
            VALUES (?, 'requested', 'queued', ?, ?)
            """,
            (operation_id, "操作已创建", now),
        )
        return operation_id

    async def create_switch(self, target_id: str, action: str = "switch") -> dict[str, Any]:
        self._find(target_id)
        async with self._lock:
            with session(self.db_path) as conn:
                runtime = _runtime_row(conn, self._default_active())
                if runtime["active_id"] == target_id:
                    raise WorkingsetConflict(f"workingset {target_id} 已经是 active")
                open_operation = conn.execute(
                    """
                    SELECT id FROM workingset_operations
                    WHERE status IN ('queued', 'running')
                    ORDER BY created_at DESC LIMIT 1
                    """
                ).fetchone()
                if open_operation:
                    raise WorkingsetConflict(f"已有切换操作正在执行: {open_operation['id']}")
                operation_id = self._create_operation(
                    conn, target_id, runtime["active_id"], action
                )
                conn.execute(
                    """
                    UPDATE workingset_runtime
                    SET status = 'switching', operation_id = ?, updated_at = ?
                    WHERE id = 1
                    """,
                    (operation_id, now_iso()),
                )
        task = asyncio.create_task(self.run_operation(operation_id))
        self._tasks[operation_id] = task
        task.add_done_callback(lambda _: self._tasks.pop(operation_id, None))
        return self.get_operation(operation_id)

    async def run_operation(self, operation_id: str) -> dict[str, Any]:
        async with self._lock:
            operation = self.get_operation(operation_id)
            if not operation:
                raise WorkingsetError(f"未知操作: {operation_id}")
            target_id = operation["target_id"]
            previous_id = operation["previous_id"]
            target = self._find(target_id)
            previous = self._find(previous_id) if previous_id else None
            old_stopped = False
            try:
                await self._phase(operation_id, "validating", "running", "正在执行切换前预检查")
                validation = await self.validate(target_id)
                if not validation["ok"]:
                    raise WorkingsetError("；".join(validation["errors"]))

                await self._phase(operation_id, "preparing", "running", "目标工作集准备中")
                await self._invoke("prepare", target)
                await self._phase(operation_id, "draining", "running", "正在排空旧工作集请求")
                if previous:
                    await self._invoke("drain", previous)
                await self._phase(operation_id, "stopping_old", "running", "正在停止旧工作集")
                if previous:
                    await self._invoke("stop", previous)
                old_stopped = True
                await self._phase(operation_id, "starting_new", "running", "正在启动目标工作集")
                await self._invoke("start", target)
                await self._phase(operation_id, "warming", "running", "正在加载模型并执行 warm-up")
                await self._invoke("warm", target)
                await self._phase(operation_id, "switching_route", "running", "正在切换稳定服务入口")
                await self._invoke_route(target)
                with session(self.db_path) as conn:
                    conn.execute(
                        """
                        UPDATE workingset_runtime
                        SET active_id = ?, previous_id = ?, status = 'idle', operation_id = NULL, updated_at = ?
                        WHERE id = 1
                        """,
                        (target_id, previous_id, now_iso()),
                    )
                await self._phase(operation_id, "active", "active", f"{target['name']} 已成为 active")
            except Exception as exc:
                logger.exception("Workingset operation %s failed", operation_id)
                if old_stopped and previous and self.execution_mode != "disabled":
                    try:
                        await self._phase(operation_id, "rolling_back", "running", "目标工作集失败，正在恢复旧工作集")
                        await self._invoke("start", previous)
                        await self._invoke("warm", previous)
                        await self._invoke_route(previous)
                        with session(self.db_path) as conn:
                            conn.execute(
                                """
                                UPDATE workingset_runtime
                                SET status = 'idle', operation_id = NULL, updated_at = ?
                                WHERE id = 1
                                """,
                                (now_iso(),),
                            )
                        await self._phase(operation_id, "restored", "restored", "旧工作集已恢复")
                        return self.get_operation(operation_id)
                    except Exception as rollback_exc:
                        logger.exception("Workingset rollback %s failed", operation_id)
                        exc = WorkingsetError(f"切换失败，自动回滚也失败: {rollback_exc}")
                with session(self.db_path) as conn:
                    conn.execute(
                        """
                        UPDATE workingset_runtime
                        SET status = 'idle', operation_id = NULL, updated_at = ?
                        WHERE id = 1
                        """,
                        (now_iso(),),
                    )
                await self._phase(operation_id, "failed", "failed", "切换失败", str(exc))
            return self.get_operation(operation_id)

    async def _phase(
        self,
        operation_id: str,
        phase: str,
        status: str,
        message: str,
        error: str = "",
    ) -> None:
        now = now_iso()
        progress = PHASE_PROGRESS.get(phase, 0)
        finished_at = now if status in TERMINAL_OPERATION_STATUSES else None
        with session(self.db_path) as conn:
            conn.execute(
                """
                UPDATE workingset_operations
                SET status = ?, phase = ?, progress = ?, message = ?, error = ?,
                    updated_at = ?, finished_at = COALESCE(?, finished_at)
                WHERE id = ?
                """,
                (status, phase, progress, message, error, now, finished_at, operation_id),
            )
            conn.execute(
                """
                INSERT INTO workingset_operation_events(operation_id, phase, status, message, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (operation_id, phase, status, message, now),
            )

    async def _invoke(self, action: str, workingset: dict[str, Any]) -> None:
        if self.execution_mode == "mock":
            await asyncio.sleep(0)
            return
        if self.execution_mode != "http":
            raise WorkingsetError("执行器未配置")
        nodes = {node["id"]: node for node in self.configuration["nodes"]}
        endpoint = {
            "prepare": "prepare",
            "drain": "drain",
            "stop": "stop",
            "start": "start",
            "warm": "warm",
        }[action]
        async with httpx.AsyncClient(
            trust_env=False,
            timeout=httpx.Timeout(self.agent_timeout, connect=min(3.0, self.agent_timeout)),
        ) as client:
            for node_id in self._service_nodes(workingset):
                node = nodes.get(node_id)
                if not node or not node.get("agent_url"):
                    raise WorkingsetError(f"节点 {node_id} 未配置 node agent")
                response = await client.post(
                    f"{node['agent_url']}/v1/workingsets/{endpoint}",
                    json={"workingset": workingset["id"], "node_id": node_id},
                )
                response.raise_for_status()

    async def _invoke_route(self, workingset: dict[str, Any]) -> None:
        if self.execution_mode == "mock":
            await asyncio.sleep(0)
            return
        if self.execution_mode != "http" or not self.gateway_url:
            raise WorkingsetError("未配置 workingset gateway")
        async with httpx.AsyncClient(
            trust_env=False,
            timeout=httpx.Timeout(self.agent_timeout, connect=min(3.0, self.agent_timeout)),
        ) as client:
            response = await client.post(
                f"{self.gateway_url}/v1/workingsets/active",
                json={"workingset": workingset["id"]},
            )
            response.raise_for_status()

    def get_operation(self, operation_id: str) -> dict[str, Any] | None:
        with session(self.db_path) as conn:
            return _operation_row(conn, operation_id)

    async def wait_for_operation(self, operation_id: str) -> dict[str, Any] | None:
        task = self._tasks.get(operation_id)
        if task:
            await task
        return self.get_operation(operation_id)

    async def rollback_operation(self, operation_id: str) -> dict[str, Any]:
        operation = self.get_operation(operation_id)
        if not operation:
            raise WorkingsetError(f"未知操作: {operation_id}")
        previous_id = operation.get("previous_id")
        if not previous_id:
            raise WorkingsetError("这个操作没有可回滚的旧工作集")
        return await self.create_switch(previous_id, action="rollback")
