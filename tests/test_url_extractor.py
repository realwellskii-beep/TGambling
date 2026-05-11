from tgambling.url_extractor import IGNORED_DOMAINS, extract_urls


def test_extracts_https_url():
    urls = extract_urls("Зеркало https://1win-mirror-487.bet/?ref=promo тут.")
    assert len(urls) == 1
    assert urls[0].domain == "1win-mirror-487.bet"
    assert urls[0].host == "1win-mirror-487.bet"


def test_extracts_bare_domain_with_path():
    urls = extract_urls("vavada-online-12.top — рабочая ссылка")
    assert len(urls) == 1
    assert urls[0].domain == "vavada-online-12.top"
    assert urls[0].url.startswith("https://")


def test_extracts_subdomain_separately_from_domain():
    urls = extract_urls("Открой promo.1win-mirror.bet/path и поиграй")
    assert len(urls) == 1
    assert urls[0].host == "promo.1win-mirror.bet"
    assert urls[0].domain == "1win-mirror.bet"


def test_strips_trailing_punctuation():
    urls = extract_urls("открой https://example-casino.xyz/promo.")
    assert urls[0].url == "https://example-casino.xyz/promo"


def test_dedup_same_url():
    urls = extract_urls("a https://x.bet b https://x.bet c")
    assert len(urls) == 1


def test_ignores_telegram_and_youtube():
    urls = extract_urls("гайд t.me/some_guide и видео https://youtu.be/abc")
    assert urls == []
    assert "t.me" in IGNORED_DOMAINS
    assert "youtu.be" in IGNORED_DOMAINS


def test_handles_empty_and_none():
    assert extract_urls("") == []
    assert extract_urls(None) == []


def test_handles_text_with_no_urls():
    assert extract_urls("Просто текст без ссылок, привет :)") == []


def test_extracts_multiple_distinct_urls():
    urls = extract_urls(
        "Сегодня: https://a-casino.bet и https://b-slots.top — оба рабочие!"
    )
    domains = sorted(u.domain for u in urls)
    assert domains == ["a-casino.bet", "b-slots.top"]
