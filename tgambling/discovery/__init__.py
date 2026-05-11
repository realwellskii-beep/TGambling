"""Discovery sources: способы находить кандидатов-каналов.

Каждый источник реализует контракт `DiscoverySource` (см. `base.py`).
Добавление нового источника (TGStat API, Lyzem, CT-logs+reverse-search) =
один новый файл в этой папке и регистрация в `pipeline.py`.
"""
