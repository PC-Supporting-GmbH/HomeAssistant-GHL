"""Load selected production definitions without installing Home Assistant."""
from __future__ import annotations

import ast
import asyncio
import logging
import math
import sys
from types import ModuleType
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import perf_counter
from unicodedata import category
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "custom_components" / "pcs_ghl"


def load_definitions(filename, names, namespace):
    """Compile definitions from the checked-out production file, never copies."""
    path = COMPONENT / filename
    tree = ast.parse(path.read_text(encoding="utf-8"))
    nodes = [
        node for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        and node.name in names
    ]
    found = {node.name for node in nodes}
    if found != set(names):
        raise AssertionError(f"Missing production definitions in {filename}: {set(names) - found}")
    future = ast.ImportFrom(
        module="__future__", names=[ast.alias(name="annotations")], level=0
    )
    module = ast.fix_missing_locations(ast.Module(body=[future, *nodes], type_ignores=[]))
    exec(compile(module, str(path), "exec"), namespace)


def production_namespace(*, unit_of_ratio=None):
    """Provide standard dependencies; HA-dependent integration setup stays isolated."""
    module = ModuleType(f"ghl_regression_target_{len(sys.modules)}")
    sys.modules[module.__name__] = module
    namespace = module.__dict__
    namespace.update({
        "CONF_HOST": "host",
        "asyncio": asyncio,
        "Enum": __import__("enum").Enum,
        "re": __import__("re"),
        "math": math,
        "_LOGGER": logging.getLogger("ghl-regression"),
        "perf_counter": perf_counter,
        "category": category,
        "dataclass": dataclass,
        "field": field,
        "datetime": datetime,
        "timedelta": timedelta,
        "timezone": timezone,
        "defaultdict": defaultdict,
        "DeviceInfo": lambda **kwargs: kwargs,
    })
    const = COMPONENT / "const.py"
    exec(compile(const.read_bytes(), str(const), "exec"), namespace)
    functions = COMPONENT / "functions.py"
    functions_tree = ast.parse(functions.read_text(encoding="utf-8"))
    percentage_definition = next(
        node for node in functions_tree.body
        if isinstance(node, ast.Try)
        and any(isinstance(child, ast.Name) and child.id == "UNIT_PERCENTAGE"
                for child in ast.walk(node))
    )
    percentage_module = ast.Module(body=[percentage_definition], type_ignores=[])
    ha_const = ModuleType("homeassistant.const")
    ha_const.PERCENTAGE = "%"
    if unit_of_ratio is not None:
        ha_const.UnitOfRatio = unit_of_ratio
    with patch.dict(sys.modules, {"homeassistant.const": ha_const}):
        exec(compile(percentage_module, str(functions), "exec"), namespace)
    load_definitions(
        "functions.py",
        {"has_control_characters", "is_valid_description", "parse_pointcount", "device_info"},
        namespace,
    )
    api_source = (COMPONENT / "api.py").read_text(encoding="utf-8")
    api_tree = ast.parse(api_source)
    for node in api_tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id in {"_GHL_NUMBER_REPLY", "_GHL_NACK_REPLY"}
            for target in node.targets
        ):
            exec(compile(ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[])), str(COMPONENT / "api.py"), "exec"), namespace)
    load_definitions(
        "api.py", {"GHLAPIError", "GHLConnectionError", "GHLCommandUncertainError", "GHLResponseType", "GHLAPI"},
        namespace,
    )
    return namespace
