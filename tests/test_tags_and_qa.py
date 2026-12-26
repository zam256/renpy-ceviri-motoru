from renpy_tr.tags import (
    auto_repair_translation,
    protect_text,
    restore_text,
    split_text_runs,
    validate_entry,
)


def test_protect_and_restore_all_renpy_tokens():
    src = "Hello [alex], {i}welcome{/i} to [[Ankara]]!\nProgress: %d%% {w=0.5}"
    glossary = [{"source_term": "Ankara", "target_term": "Başkent", "mode": "replace"}]
    prot = protect_text(src, glossary=glossary)

    assert "[alex]" not in prot.masked
    assert "{i}" not in prot.masked
    assert "\n" not in prot.masked
    assert "%d" not in prot.masked

    # Çevirmen yer tutucuya boşluk veya küçük harf bulaştırsa bile geri yüklenmeli
    simulated = prot.masked.lower().replace("hello", "Merhaba").replace("progress:", "İlerleme:")
    restored, missing = restore_text(simulated, prot.tokens)
    assert missing == []
    assert "[alex]" in restored
    assert "{i}" in restored and "{/i}" in restored
    assert "[[Başkent]]" in restored
    assert "%d%%" in restored
    assert "\n" in restored
    assert "{w=0.5}" in restored


def test_split_text_runs_preserves_tags():
    src = "{b}[alex]{/b} said hello\nworld!"
    runs = split_text_runs(src)
    assert [r[0] for r in runs] == [True, True, True, False, True, False]


def test_qa_detects_missing_var_and_leaked_placeholder():
    src = "Hey [deniz], {color=#f00}watch out{/color}!"
    errs = validate_entry(src, "Hey Deniz, dikkat et!")
    codes = {e["code"] for e in errs}
    assert "VAR_MISMATCH" in codes
    assert "TAG_MISMATCH" in codes

    leaked = validate_entry("Hello", "Merhaba RPTG000X")
    assert any(e["code"] == "LEAKED_PLACEHOLDER" for e in leaked)
    assert auto_repair_translation("Hello", "Merhaba RPTG000X") == "Merhaba"


def test_qa_allows_unclosed_tag_if_source_also_unclosed():
    src = "{i}Cellphone alarm starts ringing..."
    tr = "{i}Cep telefonunun alarmı çalmaya başlıyor..."
    errs = validate_entry(src, tr)
    assert not any(e["code"] == "TAG_BALANCE" for e in errs)


def test_strftime_file_time_is_protected_and_skipped():
    from renpy_tr.tl_parser import is_translatable_text

    ft = "{#file_time}%A, %d %B %Y, %H:%M"
    assert is_translatable_text(ft) is False
    assert is_translatable_text("%b %d, %H:%M") is False

    src = "Saved on %A, %H:%M"
    prot = protect_text(src)
    assert "%A" not in prot.masked and "%H" not in prot.masked and "%M" not in prot.masked
    errs = validate_entry(src, "Kaydedildi % A, % H:% M")
    assert any(e["code"] == "FMT_MISMATCH" for e in errs)
