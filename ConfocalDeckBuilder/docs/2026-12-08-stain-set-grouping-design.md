# Stain-set grouping: design (short, approved 2026-12-08)

## Why
- A folder often mixes antibody panels.
- Images stained with the same panel should be adjusted together, so that contrast is comparable within a panel.
- They should also be presented together, so a deck reads panel by panel.

## Goals
- **Automatic grouping:** images with the same set of stains form a group with no setup.
- **Copying within a group:** you can copy display windows within a group.
- **Deck sections:** the deck is organized by stain set, with a divider slide per set.

## Non-goals
- PNG export doesn't change.
- No manual regrouping.

## Definitions (user decisions)
- **Stain set:** the set of fluorescence channel names after the naming panel runs.
  - Order doesn't matter: DAPI/NG2/SMA/EBF1 and DAPI/SMA/NG2/EBF1 are one group.
  - TL is ignored: images with and without TL are one group.
- **Group key:** `tuple(sorted(names))`.

## Approaches considered (Review list)
- **A. Collapsible groups in a tree (chosen by user).**
- B. Header lines in the existing list: no collapsing.
- C. A stain-set dropdown filter: hides the other sets.

## Design

### Grouping (core)
- **Group order:** groups appear in the order of their first image under the existing prefix slide order. Within a group, images keep that order.
- **Copy windows to group:** copies display windows from the current image to every other image in its group.
  - Channels are matched by name, so a different channel order still lines up.
  - Locked channels are skipped.
  - Copies go only between images of the same kind (export↔export, raw↔raw).
- **Copy windows to all:** stays as today.

### Review window
- **The tree:** a ttk.Treeview replaces the listbox.
  - Each group row reads "DAPI · NG2 · SMA · EBF1 (5 images)", using the first image's name order, and can collapse or expand.
  - Image rows sit under their group with ☑/☐.
- **Include:**
  - Toggling a group row's checkbox includes or excludes every image in the group. The group row shows ☑ (all), ☐ (none) or ◩ (some).
  - Select all / Uncheck all stay.
- **Selection:** selecting an image row shows that image as today. Selecting a group row selects its first image.
- **Reload:** when options change, a reload keeps which groups are collapsed and keeps the selected image.

### Deck
- **Divider slides:** with 2 or more stain sets, each set starts with a divider slide.
  - The title is the stain names joined with " · ", each name in its channel label color, using the band from the first image of the group.
  - A subtitle gives "N images".
  - The slide has the same white background and type as the other slides.
- **Divider option:** a main-window checkbox "Divider slide per stain set", on by default and saved in prefs, turns dividers off.
- **Slide order:** slides are always ordered by group.
- **Count:** the done message counts image slides only.

## Builder's calls
- The divider layout details, and that the image count includes only images that are in the deck.
- Treeview styling under sv_ttk.
