# Bundled fonts

Every family is licensed under the SIL Open Font License 1.1 (the licences are beside the files: `OFL-Liberation.txt` for
Liberation Serif, Sans and Mono, `OFL-Inter.txt`, `OFL-SpaceGrotesk.txt`).

| family | files | metric twin of / use | source |
| --- | --- | --- | --- |
| Liberation Serif | LiberationSerif-*.ttf, LiberationSerif-*.woff2 | Times New Roman: titles (the conference-talk look) | LibreOffice 25.x bundle (`/Applications/LibreOffice.app/Contents/Resources/fonts/truetype`); `.woff2` companion faces compressed from the `.ttf` sources |
| Liberation Sans | LiberationSans-*.ttf, LiberationSans-*.woff2 | Helvetica / Arial: body, takeaway bars, captions | LibreOffice 25.x bundle; `.woff2` companion faces compressed from the `.ttf` sources |
| Liberation Mono | LiberationMono-*.ttf, LiberationMono-*.woff2 | Courier New (0.6 em advance): code, file names, the monospace stacks of an imported HTML deck (`family: mono`) | LibreOffice 25.x bundle (version 2.1.5, 2026-12-06); `.woff2` companion faces compressed from the `.ttf` sources |
| Carlito | Carlito-*.ttf, Carlito-*.woff2 | Calibri: the previous deck's look (theme `calibri`) | LibreOffice 25.x bundle; `.woff2` companion faces compressed from the `.ttf` sources |
| Inter | Inter-Variable.ttf, Inter-Italic-Variable.ttf, Inter-Variable.woff2, Inter-Italic-Variable.woff2 | the typeface of Claude Slides decks (text); variable: weight 100-900 and optical size 14-32 | github.com/google/fonts, `ofl/inter` (876 576 and 906 596 bytes), 2026-11-17; `.woff2` companion faces compressed from the `.ttf` sources |
| Space Grotesk | SpaceGrotesk-Variable.ttf, SpaceGrotesk-Variable.woff2 | the typeface of Claude Slides decks (headings); variable: weight 300-700 | github.com/google/fonts, `ofl/spacegrotesk` (136 676 bytes), 2026-11-17; `.woff2` companion face compressed from the `.ttf` sources |

Bundling them makes a deck render the same on every machine and in the exported PDF (Chrome embeds them). Standalone `.html` decks embed only the selective `.woff2` faces used by the deck (`#livedeck-fonts`), while the `.ttf` files remain alongside them for server, CSS, and `.pptx` import compatibility. A deck imported from
a .pptx that embeds Inter or Space Grotesk uses these full faces instead of the subsets in the file, so characters typed later
stay in the same face; any other embedded typeface is written to the deck's `fonts/`.
