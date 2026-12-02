# The name and the icon

![The nine icons](icons.png)

Chosen on 2 December 2026: the name **Handstream** (9 below) and the icon **Waves** (`icons/02-waves`). The app used
to be called PhoneShare, a working title. Waves is the app's icon (`handstream/icon.ico`, drawn again by
`tools/draw_intro.py` with the intro's pictures) and the README's (`assets/handstream*`). The rest is kept as the
record of what was looked at.

## Names

They follow the family's pattern (Freepad, Lyrelight, Keyrondo, Downstream): two words made into one, one
saying what it's about (palm, hand, tap, twin) and one that gives it character.

Looked up on 2 December 2026: the .com and .app registries (RDAP), GitHub repositories with the name in them, and a
web search. That isn't a trademark search. Before publishing, look the chosen one up at USPTO, EUIPO and WIPO's
Global Brand Database.

| # | Name | Why | .com | .app | GitHub | Close to |
|---|---|---|---|---|---|---|
| 1 | **Twinmotif** | a motif is a theme that comes back: one picture, on two screens | free | free | none | – |
| 2 | **Palmbeacon** | the phone in your palm sends its screen out | free | free | none | – |
| 3 | **Palmferry** | carries what's in your palm across to the PC | free | free | none | FerryPAL, software for ferry operators |
| 4 | **Handlantern** | the light you carry, shown on the desk | free | free | none | – |
| 5 | **Taptandem** | you tap here, the phone follows: the two in tandem | free | free | none | – |
| 6 | **Refrainlight** | a refrain comes back: your phone's screen, again on the PC; "light" as in Lyrelight | free | free | none | – |
| 7 | **Palmlumen** | the light of the screen in your palm | free | free | none | – |
| 8 | **Unisonpad** | phone and PC in unison; "pad" as in Freepad | free | free | none | – |
| 9 | **Handstream** | what's in your hand, streamed to the desk; Downstream's sibling | taken | free | none | ScreenStream, Android screen sharing |

Left out: Duetlight and Pocketduet, because Duet Display is an app in this same field (a phone or tablet as a
second screen). Every name works with "EG" in front as well.

## Icons

Drawn with Keyrondo's code (`tools/icon_parts.py` and the frame of `tools/draw_concepts.py`): the same tile, the
same orange, grey and white, the same bevels and shadows, the same checks. Only the nine drawings are new.

Each folder in `icons` has four variants, each as `.svg` (one drawing), `.png` (512 px) and `.ico` (16, 20, 24,
30, 32, 36, 40, 48, 60, 64, 72, 80, 96, 128 and 256 px):

| | |
|---|---|
| `icon` | on the dark tile of EG Player, Freepad and Keyrondo |
| `icon-light` | on orange, for Windows' light mode |
| `bare-dark` | without a tile, for dark taskbars |
| `bare-light` | without a tile, for light taskbars |

Made after Microsoft's guidelines for Windows app icons, as Keyrondo's were:

- drawn on the 48 x 48 grid, seen straight from the front, no letters, one or two metaphors, as few shapes as possible;
- one hue (orange) plus greys in light, medium and dark, so that the shapes can be told apart without colour;
- up to 48 px drawn anew: larger shapes, no shadows, straight edges on whole pixels, and 24 px and below simplified;
- the bare ones have 98 to 100 % of their area at a contrast of 3:1 or more with the taskbar, and a margin of at
  least 6 px of 256, measured in [checks.txt](checks.txt). The dark tile on a light taskbar: 48 to 66 %. On orange
  for light mode, Window, Larger and Overlap fall below half (29 to 42 %): their big light shapes sit close to a
  light taskbar.

Waves, at 16 px, is close to the usual signal and feed symbols.

`tools/draw_concepts.py` draws all of it again; `--sheet` draws only `icons.png`.
