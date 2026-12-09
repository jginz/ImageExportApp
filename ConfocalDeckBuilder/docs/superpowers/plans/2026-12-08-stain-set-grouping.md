# Stain-Set Grouping Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Group images by stain set in the Review window and in the deck: a collapsible tree, copying windows within a group, and a divider slide per set.

**Architecture:** Pure grouping helpers in core.py feed both the deck builder (group ordering plus divider slides) and review.py (a Treeview built from the same groups). app.py adds one option and passes it through.

**Tech Stack:** Python 3.12, Tk/ttk (Treeview), python-pptx, pytest; run under xvfb.

**Spec:** `docs/2026-12-08-stain-set-grouping-design.md`

## Global Constraints
- Group key = `tuple(sorted(sample.names))`. TL is never in `names`, so images with and without TL group together.
- Group order = the order of each group's first image after `core.order_samples(samples, prefix_order)`. Within a group, images keep that order.
- Group label = the first image's `names` joined with `" · "`.
- Copy windows to group: matches channels by name, skips locked channels, and copies only between samples of the same `kind`.
- Divider slides are added only when the deck has ≥ 2 groups among the included samples, and only if `Options.group_dividers` (default `True`).
- PNG export doesn't change.

## Review Focus
- A group where some images are excluded → the divider count shows only the included images, and a group with no included images gets no divider. Test in Task 1.
- One image of a group fails to load during the build (skipped) → the divider still appears before the group's first successful slide, and a group whose images all fail gets no divider. Test in Task 1.
- The naming panel changes so that an image moves to another group while Review is open → the tree rebuilds with the image under its new group, and the selection is kept. Test in Task 2.
- A group row is clicked while that group's images are still loading → no crash, and the first image is selected and shows "Loading…". Test in Task 2.
- Two stain sets differ only in order (DAPI/NG2/SMA vs DAPI/SMA/NG2) → one group. Test in Task 1.

---

### Task 1: Grouping helpers, copy-to-group, divider slides

**Files:**
- Modify: `core.py`
- Modify: `tests/test_core.py`

**Interfaces:**
- Produces:
  - `stain_key(s) -> tuple[str, ...]`.
  - `group_samples(samples, prefix_order) -> list[tuple[tuple[str, ...], list[Sample]]]`, ordered as in Global Constraints.
  - `apply_to_group(settings, source_key, samples) -> None`.
  - `Options.group_dividers: bool = True`.
  - `build_deck` orders slides by group and inserts dividers. The divider slide's title textbox is named `"Divider"` and its subtitle `"Divider count"`.
  - `build_deck`'s return value and its `skipped=` keyword keep today's meaning.

- [ ] **Step 1: Write failing tests**

```python
def test_order_insensitive_and_tl_ignored(): # Sample stubs: names DAPI,NG2,SMA vs DAPI,SMA,NG2 (one has_tl) -> one group, len 2
def test_group_order_follows_prefix_order(): # prefixes ["B","A"]: group of B-first image comes first; members keep order
def test_apply_to_group_only_same_group_same_kind_unlocked():
def test_deck_has_divider_per_group_when_two_or_more(tmp_path): # 2 stain sets -> slide names sequence: Divider, img, img, Divider, img
def test_no_divider_for_single_group_or_option_off(tmp_path):
def test_divider_counts_only_included_and_skips_empty_group(tmp_path):
def test_divider_survives_skipped_image_and_absent_for_all_failed_group(tmp_path):
def test_divider_title_runs_colored_by_band(tmp_path): # run colors are CHANNEL_COLORS by band
```

- [ ] **Step 2: Run** `xvfb-run -a .venv/bin/python -m pytest tests/test_core.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
  - **Slide order:** `build_deck` orders the included samples through `group_samples` before preparation, so dividers are known up front.
  - **When a divider is added:** while assembling, emit a group's divider just before that group's first successfully assembled slide. The count is the group's included samples minus any that were skipped. Keep a reference to the divider slide and finalize its count text once the group is complete, because a later image in the group can still fail.
  - **Divider title colors:** taken from the first successful image's prepared channel bands.
  - **Divider look:** the white background, Calibri, and the title at 32 pt bold centered vertically, with the count at 14 pt in gray `6B7280` below it.
- [ ] **Step 4: Run.** Expected: PASS, and the full suite is green.
- [ ] **Step 5: Commit** `feat: group slides by stain set with divider slides`.

### Task 2: Review window tree with collapsible groups

**Files:**
- Modify: `review.py`
- Modify: `tests/test_review_smoke.py` and `tests/test_review_logic.py`

**Interfaces:**
- Consumes: `core.group_samples`, `core.apply_to_group`, `core.apply_to_all` (Task 1).
- Produces:
  - `ReviewWindow.reload(samples, settings)` keeps working, rebuilding the tree.
  - The group header text helper is `group_label(key_samples) -> "DAPI · NG2 · SMA · EBF1 (5 images)"`.
  - `include_state(settings, samples) -> "all" | "none" | "some"` maps to the ☑ / ☐ / ◩ marks.

- [ ] **Step 1: Write failing tests**
  - Logic tests: `group_label` and `include_state`.
  - Smoke tests on a tmp copy that mixes two stain sets:
    - the tree shows 2 group rows with their children
    - collapsing a group survives `reload`
    - toggling the group checkbox excludes the whole group, and the header shows ☐
    - one child toggled gives ◩
    - selecting a group row selects its first image
    - "Copy windows to group" changes the same-group image and leaves the other group unchanged
    - an image moving group after a naming change appears under its new group with the selection kept
    - selecting a group row while it's loading doesn't crash
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
  - **The tree:**
    - Replace the Listbox with a `ttk.Treeview` (show="tree") plus a vertical scrollbar.
    - Group rows are open by default.
    - The checkbox mark is the first character of each row's text.
  - **Toggling include:** clicking on the mark region (the first ~24 px of the text column, via `identify`) or pressing the Space key toggles include. Toggling a group row sets every child.
  - **Keyboard:** Up/Down move through image rows, skipping group rows; Left/Right collapse and expand.
  - **Buttons:** "Copy windows to group" and "Copy windows to all" (the latter is today's "Apply windows to all samples", renamed).
  - **Keep:** Select all / Uncheck all, Include in deck, background loading/prefetch (prefetch follows visible image order), and on_change after edits.
- [ ] **Step 4: Run** the full suite under xvfb. Expected: PASS.
- [ ] **Step 5: Commit** `feat: review tree grouped by stain set`.

### Task 3: Main-window option, prefs, README

**Files:**
- Modify: `app.py`, `README.md`
- Modify: `tests/test_app_smoke.py`

**Interfaces:**
- Consumes: `Options.group_dividers` (Task 1).
- Produces: nothing new.

- [ ] **Step 1: Write a failing smoke test.** The "Divider slide per stain set" checkbox exists, defaults to on, is saved and restored through prefs (key `group_dividers`), and reaches `Options.group_dividers`. Toggling it causes no rescan.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** Add the checkbox in the Options frame next to "Show title". Add 2–4 README lines on grouping, the tree, the copy buttons and dividers.
- [ ] **Step 4: Run** the full suite under xvfb. Expected: PASS.
- [ ] **Step 5: Commit** `feat: divider slide option`.
