import asyncio
import json
from types import SimpleNamespace

from app.db import init_db
from app.workingsets import WorkingsetController, load_configuration


def controller_for(path, mode="mock", **overrides):
    values = {
        "database_path": path,
        "workingset_active": "deepseek-prod",
        "workingset_execution_mode": mode,
        "workingset_gateway_url": "",
        "node_agent_timeout_seconds": 1,
    }
    values.update(overrides)
    return WorkingsetController(settings_obj=SimpleNamespace(**values))


def test_default_configuration_contains_both_cluster_sets():
    config = load_configuration(SimpleNamespace(workingsets_config_path=None))

    assert [item["id"] for item in config["workingsets"]] == [
        "deepseek-prod",
        "minimax-h3-local",
    ]
    h3 = config["workingsets"][1]
    assert len(h3["services"]) == 3
    assert {service["nodes"][0] for service in h3["services"]} == {"spark0", "spark1", "spark2"}


def test_config_file_can_override_nodes_and_workingsets(tmp_path):
    path = tmp_path / "workingsets.json"
    path.write_text(
        json.dumps(
            {
                "nodes": [{"id": "test-node", "agent_url": "http://agent"}],
                "workingsets": [
                    {
                        "id": "test-set",
                        "name": "Test set",
                        "services": [{"id": "test-service", "nodes": ["test-node"]}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    config = load_configuration(SimpleNamespace(workingsets_config_path=path))

    assert config["nodes"][0]["id"] == "test-node"
    assert config["workingsets"][0]["services"][0]["nodes"] == ["test-node"]


def test_disabled_execution_mode_explains_safe_block(tmp_path):
    db_path = tmp_path / "workingsets.db"
    init_db(db_path)
    controller = controller_for(db_path, mode="disabled")

    result = asyncio.run(controller.validate("minimax-h3-local"))

    assert result["ok"] is False
    assert any("执行器未配置" in error for error in result["errors"])


def test_mock_switch_records_state_and_can_roll_back(tmp_path):
    db_path = tmp_path / "workingsets.db"
    init_db(db_path)
    controller = controller_for(db_path, mode="mock")

    async def exercise():
        operation = await controller.create_switch("minimax-h3-local")
        completed = await controller.wait_for_operation(operation["id"])

        assert completed["status"] == "active"
        assert completed["phase"] == "active"
        assert completed["action"] == "switch"
        assert [event["phase"] for event in completed["events"]][-1] == "active"
        assert controller.summary()["active_id"] == "minimax-h3-local"

        rollback = await controller.rollback_operation(operation["id"])
        restored = await controller.wait_for_operation(rollback["id"])

        assert restored["status"] == "active"
        assert restored["action"] == "rollback"
        assert controller.summary()["active_id"] == "deepseek-prod"

    asyncio.run(exercise())
