# Bundled fonts

Every family is licensed under the SIL Open Font License 1.1 (the licences are beside the files: `OFL-Liberation.txt` for
Liberation Serif, Sans and Mono, `OFL-Inter.txt`, `OFL-SpaceGrotesk.txt`).

| family | files | metric twin of / use | source |
| --- | --- | --- | --- |
| Liberation Serif | LiberationSerif-*.ttf | Times New Roman: titles (the conference-talk look) | LibreOffice 25.x bundle (`/Applications/LibreOffice.app/Contents/Resources/fonts/truetype`) |
| Liberation Sans | LiberationSans-*.ttf | Helvetica / Arial: body, takeaway bars, captions | LibreOffice 25.x bundle |
| Liberation Mono | LiberationMono-*.ttf | Courier New (0.6 em advance): code, file names, the monospace stacks of an imported HTML deck (`family: mono`) | LibreOffice 25.x bundle (version 2.1.5, 2026-12-06) |
| Carlito | Carlito-*.ttf | Calibri: the previous deck's look (theme `calibri`) | LibreOffice 25.x bundle |
| Inter | Inter-Variable.ttf, Inter-Italic-Variable.ttf | the typeface of Claude Slides decks (text); variable: weight 100-900 and optical size 14-32 | github.com/google/fonts, `ofl/inter` (876 576 and 906 596 bytes), 2026-11-17 |
| Space Grotesk | SpaceGrotesk-Variable.ttf | the typeface of Claude Slides decks (headings); variable: weight 300-700 | github.com/google/fonts, `ofl/spacegrotesk` (136 676 bytes), 2026-11-17 |

Bundling them makes a deck render the same on every machine and in the exported PDF (Chrome embeds them). A deck imported from
a .pptx that embeds Inter or Space Grotesk uses these full faces instead of the subsets in the file, so characters typed later
stay in the same face; any other embedded typeface is written to the deck's `fonts/`.
