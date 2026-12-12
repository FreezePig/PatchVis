# PatchVis workbench

## Direction
A clinical image bench for inspecting existing pathology patches and independently browsing slides. Image space carries the identity; controls stay quiet and specific to provenance, versions and location. All interface labels use concise Chinese, with resource identifiers retained verbatim.

## Tokens
- Navy `#233d56`: application header and primary actions.
- Pale blue `#edf3f8`: working surface and selected surrounds.
- Ink `#1e2c3a`: text.
- Muted `#5a6e7d`: supporting text.
- White `#ffffff`: image surrounds and panels.
- Selected blue `#315e80`: selected image outline and focus.

Arial throughout, 13–14px controls/body, 11–12px provenance, 18–22px section names. Left alignment. Borders indicate pane boundaries and selection, never decoration. No gradients, ornamental analytics, marketing header or fabricated counts.

## Layout
```
[PatchVis] [workspace picker]                       [demo] [new workspace]
[source / collections] [patch | slide] [import / export / jobs]
[source / collections] [filter + stable pagination] [original + version]
[source / collections] [        image gallery     ] [metadata + context]
                       [comparison tray / images]
```
Desktop has a narrow source rail, dominant flexible image gallery and readable detail pane. Slide mode gives the viewer the main area and retains the source rail. Mobile stacks the rail, gallery and detail, with a collapsible source section, touch-sized buttons and no page-wide horizontal overflow.

## Brief review and self-critique
The initial generic dashboard concept was removed: there are no summary stat cards. The distinctive element is the framed image contact sheet and linked slide footprint; all counts reflect actual query/job results. Context appears only for an eligible current binding. Inline panels make repair and regeneration visibly separate operations. Raster images and a geometric footprint are image inspection UI, not statistical charts; no plotting code or artificial chart was added. Tight desktop density is balanced by wrapping action bars and stacking panes on small screens. Keyboard navigation is scoped to gallery focus so typing and form controls remain safe.
