"""Debug-only task registrations.

Test controls, probes, and diagnosis tasks are intentionally excluded from the
formal app configuration. ``main_debug.py`` installs them for development runs.
"""

DEBUG_ONETIME_TASKS = [
    ["src.tasks.EtheriaProbeTask", "EtheriaProbeTask"],
    ["src.tasks.EtheriaMapCollectionProbeTask", "EtheriaMapCollectionProbeTask"],
    ["src.tasks.EtheriaOneTimeTask", "EtheriaOneTimeTask"],
    ["src.tasks.EtheriaDiagnosisTask", "EtheriaDiagnosisTask"],
]

DEBUG_TRIGGER_TASKS = []


def install_debug_tasks(config):
    """Install debug-only task registrations without duplicates."""
    existing = {tuple(item) for item in config.get("onetime_tasks", [])}
    for registration in DEBUG_ONETIME_TASKS:
        if tuple(registration) not in existing:
            config.setdefault("onetime_tasks", []).append(registration)
    existing_triggers = {tuple(item) for item in config.get("trigger_tasks", [])}
    for registration in reversed(DEBUG_TRIGGER_TASKS):
        if tuple(registration) not in existing_triggers:
            config.setdefault("trigger_tasks", []).insert(0, registration)
    return config
