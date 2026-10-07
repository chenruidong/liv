# talk example

The conference-talk style: an agenda that comes back with a different focus, takeaway bars, citations, a four-step
build. The images come from the user's own interview talk and are **not in git**. They live in the user's Dropbox at

    projects/presentation/figures/talk/

On a machine with that Dropbox, link them in (the path is gitignored). The Dropbox folder is at a different place on
each machine: `/Users/rc/MIT Dropbox/Ruidong Chen` on the iMac, `/Volumes/Drive1T/MIT Dropbox/Ruidong Chen` on the Mac mini.

```bash
DROPBOX="/Users/rc/MIT Dropbox/Ruidong Chen"      # the Mac mini: "/Volumes/Drive1T/MIT Dropbox/Ruidong Chen"
ln -s "$DROPBOX/projects/presentation/figures/talk" examples/talk/figures
```

Without the figures, `livedeck check` reports the missing files and the figure slides render empty frames; the tests
that read this example skip themselves or draw stand-in images.
