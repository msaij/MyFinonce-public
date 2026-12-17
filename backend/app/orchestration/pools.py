"""Makes sure every pool the jobs use has its limit stored before any run can queue on it.

Why: Dagster stores a pool's limit (from dagster.yaml's `pools > default_limit`) the first
time a queued run names the pool, but the run queue reads the stored limits before that,
so on that very first pass the pool counts as unlimited. Seen 2026-11-22: three NAV-history
downloads ran at once against a limit of two, until the next pass. Creating the limit up
front closes that gap. A limit already stored -- including one changed in the UI -- is
left as it is.

Run by `scripts\\dev.ps1 dagster` after the containers start, and by the schedules before
they request runs: `python -m app.orchestration.pools`.
"""

from typing import Dict, Iterable, List, Optional

#: Every pool a job in app.orchestration names, with the limit it starts with: None for
#: dagster.yaml's default_limit. A new pool belongs here too.
#:   amfi_history  NAV history: a day is a small report, so several download at once.
#:   amfi_ter      TER history: AMFI's TER portal throttles, so one month at a time.
POOL_LIMITS: Dict[str, Optional[int]] = {"amfi_history": None, "amfi_ter": 1}
POOLS = tuple(POOL_LIMITS)


def ensure_pools(instance, pools: Iterable[str] = POOLS) -> List[str]:
    """Stores the starting limit for each pool that has none yet; returns those it created."""
    storage = instance.event_log_storage
    existing = storage.get_concurrency_keys()
    created = []
    for pool in pools:
        if pool in existing:
            continue
        limit = POOL_LIMITS.get(pool)
        if limit is None:
            if storage.initialize_concurrency_limit_to_default(pool):
                created.append(pool)
        else:
            storage.set_concurrency_slots(pool, limit)
            created.append(pool)
    return created


if __name__ == "__main__":
    from dagster import DagsterInstance

    with DagsterInstance.get() as inst:
        made = ensure_pools(inst)
        for pool in POOLS:
            info = inst.event_log_storage.get_concurrency_info(pool)
            state = "created" if pool in made else "already set"
            print(f"Pool {pool}: limit {info.slot_count} ({state}).")
