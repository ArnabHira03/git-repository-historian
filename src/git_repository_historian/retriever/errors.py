from __future__ import annotations


class RetrieverError(Exception):
    pass


class RetrieverSettingsError(RetrieverError):
    pass


class QuestionError(RetrieverError):
    pass
