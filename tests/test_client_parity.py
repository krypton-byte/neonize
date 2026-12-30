"""Sync (NewClient) and async (NewAClient) clients are maintained by hand; catch drift."""

import inspect
import os

os.environ["SPHINX"] = "1"

import pytest

from neonize import client as sync_mod
from neonize.aioze import client as async_mod

PAIRS = [
    ("NewClient", "NewAClient"),
    ("ContactStore", "ContactStore"),
    ("ChatSettingsStore", "ChatSettingsStore"),
    ("ClientFactory", "ClientFactory"),
]
# Intentional differences: async-only event-loop helper.
ALLOWED_ONLY = {"idle"}
# ClientFactory.stop is an instance method in sync, staticmethod in async.
ALLOWED_PARAM_DIFF = {("ClientFactory", "stop")}


def _public(cls):
    return {n for n in dir(cls) if not n.startswith("_")}


@pytest.mark.parametrize(("sync_name", "async_name"), PAIRS)
def test_public_api_matches(sync_name, async_name):
    a, b = getattr(sync_mod, sync_name), getattr(async_mod, async_name)
    assert (_public(a) ^ _public(b)) - ALLOWED_ONLY == set()
    for name in _public(a) & _public(b):
        fa, fb = getattr(a, name), getattr(b, name)
        if not (callable(fa) and callable(fb)) or (sync_name, name) in ALLOWED_PARAM_DIFF:
            continue
        pa = [p for p in inspect.signature(fa).parameters if p != "self"]
        pb = [p for p in inspect.signature(fb).parameters if p != "self"]
        assert pa == pb, f"{sync_name}.{name}: {pa} != {pb}"
