from naming import NamingConfig, Slot, resolve_names


def test_default_reads_words_after_dapi():
    names, prefix, _ = resolve_names("BRPC-26_DAPI_CD31_aSMA_Ki67_20X_001", NamingConfig(), 4)
    assert names == ["DAPI", "CD31", "aSMA", "Ki67"] and prefix == "BRPC-26"


def test_reorder_and_fixed():
    cfg = NamingConfig(slots=[Slot("word", 1), Slot("word", 3), Slot("word", 2), Slot("fixed", label="CD31")])
    names, _, _ = resolve_names("BRPC-26_DAPI_aSMA_Ki67_20X_001", cfg, 4)
    assert names == ["DAPI", "Ki67", "aSMA", "CD31"]


def test_custom_start_word_and_blank_start():
    assert resolve_names("S1_Hoechst_A_B_C_40X", NamingConfig(start_word="Hoechst"), 4)[0] == ["Hoechst", "A", "B", "C"]
    assert resolve_names("S1_A_B_C_D_40X", NamingConfig(start_word=""), 4)[0] == ["A", "B", "C", "D"]


def test_extra_words_dropped_and_stops_at_magnification():
    assert resolve_names("3767_DTd7_DAPI_LEL_Ki67_SFN_Ag_40X_24mar26", NamingConfig(), 4)[0] == ["DAPI", "LEL", "Ki67", "SFN"]


def test_missing_name_gives_reason():
    names, _, why = resolve_names("S1_DAPI_A_40X", NamingConfig(), 4)
    assert names is None and "C3" in why


def test_all_fixed_works_without_start_word():
    cfg = NamingConfig(slots=[Slot("fixed", label=x) for x in "ABCD"])
    assert resolve_names("whatever_name", cfg, 4)[0] == list("ABCD")


def test_roundtrip_dict():
    cfg = NamingConfig(start_word="X", slots=[Slot("fixed", label="Q")] * 4)
    assert NamingConfig.from_dict(cfg.to_dict()) == cfg


def test_missing_start_word_fails_word_slot_with_reason():
    names, prefix, why = resolve_names("S1_A_B_C_D", NamingConfig(), 4)
    assert names is None and "C1" in why and prefix == "S1_A_B_C_D"


def test_empty_fixed_label_fails_with_reason():
    cfg = NamingConfig(slots=[Slot("word", 1), Slot("word", 2), Slot("word", 3), Slot("fixed", label="  ")])
    names, _, why = resolve_names("S1_DAPI_A_B_40X", cfg, 4)
    assert names is None and "C4" in why


def test_from_dict_tolerates_missing_keys():
    cfg = NamingConfig.from_dict({})
    assert cfg == NamingConfig()
    cfg = NamingConfig.from_dict({"slots": [{"mode": "fixed", "label": "Z"}]})
    assert cfg.start_word == "DAPI" and cfg.slots == [Slot("fixed", label="Z")]


def test_duplicate_names_get_a_channel_suffix():
    names, _, why = resolve_names("x_DAPI_GFP_GFP_CD31_40X", NamingConfig(), 4)
    assert names == ["DAPI", "GFP", "GFP (C3)", "CD31"] and why == ""


def test_fluorescence_named_tl_is_renamed():
    cfg = NamingConfig(slots=[Slot("word", 1), Slot("fixed", label="TL"), Slot("word", 2), Slot("word", 3)])
    assert resolve_names("x_DAPI_A_B_40X", cfg, 4)[0] == ["DAPI", "TL (C2)", "A", "B"]
