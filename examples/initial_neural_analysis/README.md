# initial_neural_analysis example

The v0 neural-analysis deck, imported from the old `slides.py` with `livedeck import`. Its figures are unpublished
derived data and are **not in git**. They live in the user's Dropbox at

    projects/presentation/figures/initial_neural_analysis/

On a machine with that Dropbox, link them in (the path is gitignored). The Dropbox folder is at a different place on
each machine: `/Users/rc/MIT Dropbox/Ruidong Chen` on the iMac, `/Volumes/Drive1T/MIT Dropbox/Ruidong Chen` on the Mac mini.

```bash
DROPBOX="/Users/rc/MIT Dropbox/Ruidong Chen"      # the Mac mini: "/Volumes/Drive1T/MIT Dropbox/Ruidong Chen"
ln -s "$DROPBOX/projects/presentation/figures/initial_neural_analysis" examples/initial_neural_analysis/figures
```

Without the figures, `livedeck check` reports the missing files and the figure slides render empty frames; the tests
that read this example skip themselves.
