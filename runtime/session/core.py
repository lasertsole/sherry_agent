import threading
from typing import final
from abc import ABC, abstractmethod
from loguru import logger


class SessionRegister(ABC):
    _instances = {}
    # RLock: clear_all_register_sessions re-enters it via subclass().__new__.
    # Guards singleton creation and registry scans.
    _registry_lock = threading.RLock()
    #: Set by ``__new__`` before the subclass ``__init__`` runs.
    _initialized: bool

    def __new__(cls, *args, **kwargs):
        with SessionRegister._registry_lock:
            if cls not in cls._instances:
                instance = super().__new__(cls)
                instance._initialized = False
                cls._instances[cls] = instance
            return cls._instances[cls]

    @abstractmethod
    def clear_session(self, session_id: str) -> bool:
        raise NotImplementedError

    @classmethod
    @final
    def clear_all_register_sessions(cls, session_id: str) -> None:
        with SessionRegister._registry_lock:
            for subclass in cls.__subclasses__():
                if subclass in cls._instances and cls._instances[subclass] is not None:
                    instance = subclass()
                    instance.clear_session(session_id)


def clear_all_register_sessions(session_id: str, clear_persistent_states: bool = False) -> None:
    from runtime.session.scope import clear_session_scopes

    SessionRegister.clear_all_register_sessions(session_id)
    clear_session_scopes(session_id)

    if clear_persistent_states:
        from runtime import state_register_db

        try:
            states = state_register_db.get_all_states(session_id)
            for key in states:
                _ = state_register_db.delete_state(session_id, key)
            logger.debug(
                f"Cleared {len(states)} state_register_db variable(s) for session_id={session_id}"
            )
        except Exception:
            logger.exception(f"Failed to clear state_register_db for session_id={session_id}")
