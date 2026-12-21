from __future__ import annotations


class StoreError(Exception):
    pass


class IndexRefusedError(StoreError):
    pass


class IndexDamagedError(StoreError):
    def __init__(self) -> None:
        super().__init__("the index is damaged and has to be built again")


class IndexTablesError(StoreError):
    def __init__(self) -> None:
        super().__init__("the index was made by a different version of this program")


class IndexBusyError(StoreError):
    def __init__(self) -> None:
        super().__init__("another process is updating the index")


class IndexAccessError(StoreError):
    def __init__(self) -> None:
        super().__init__("the index could not be read or written")


class UnsupportedDatabaseError(StoreError):
    pass


class SearchRequestError(StoreError):
    pass


class ViewClosedError(StoreError):
    def __init__(self) -> None:
        super().__init__("the read view is closed")


class ViewOpenError(StoreError):
    def __init__(self) -> None:
        super().__init__("a read view is open on this index")
