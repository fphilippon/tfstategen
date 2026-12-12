from dataclasses import dataclass, field


@dataclass(frozen=True)
class Case:
    config: dict
    import_id: str
    state_id: str | None = None
    files: dict[str, bytes] = field(default_factory=dict)
