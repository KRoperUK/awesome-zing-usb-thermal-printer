# awesome-zing-usb-thermal-printer

A working CUPS driver for the **"Zing Printer"** USB thermal label printer — a
300 dpi Rongta rebadge, USB ID `0fe6:811e` — plus notes on everything the
hardware does that the documentation does not tell you.

The vendor ships a macOS driver that emits **ZPL**. This printer ignores ZPL
completely: no feed, no error, no reaction. So does every ZPL tool you might
reach for. If you have one of these and nothing comes out of it, this repository
is for you.

It also works on Rongta-family units with the same `0fe6:811e` bridge. The
protocol findings below are what matter; the geometry is configuration.

---

## What it does

The filter takes a PDF from CUPS, renders it to a 1-bit bitmap with `pdftoppm`,
and emits ESC/POS raster (`GS v 0`) sized to your label.

Because the conversion happens on the print server, **no client driver is needed
on any OS**. macOS, Windows and Linux all just add an IPP printer.

```
CUPS/PDF -> zing-escpos -> pdftoppm -mono -> 1-bit bitmap -> pitch canvas -> ESC/POS raster
```

---

## The findings

Everything here was measured on the hardware, because the printer has no way to
tell you anything. Its status endpoints are silent: `~HS`, `DLE EOT` and even the
IEEE-1284 device ID read return nothing over USB, so printed paper is the only
signal you get.

### It speaks ESC/POS raster, and nothing else

The IEEE-1284 ID is honest about the command set, even though it is wrong about
everything else:

```
MANUFACTURER:;COMMAND SET:ESC/POS;MODEL:Zing Printer;COMMENT:Impact Printer;ACTIVE COMMAND:ESC/POS;
```

(`COMMENT:Impact Printer` is canned firmware nonsense — the engine is thermal.)

Verified by test:

| Input | Result |
|---|---|
| ZPL (`^XA…^XZ`, including a full raster with `^GF`) | ignored entirely |
| TSPL (`SIZE`, `GAP`, `CLS`, `TEXT`, `PRINT 1,1`) | ignored entirely |
| ESC/POS text (`ESC @`, `ESC !`, newlines) | feeds a little, prints nothing |
| ESC/POS self-test (`GS ( A`) | nothing |
| **ESC/POS raster (`GS v 0`)** | **prints** |

Only raster works. Do not waste an evening on fonts and text commands.

### Raster is drawn rotated 180 degrees

A block capital `F` sent the right way up comes out upside down. The filter
inverts both axes to compensate. The vendor driver encodes the same quirk as
`^POI` in its ZPL output, which is a good hint that it is a property of the
firmware's raster path rather than a coincidence.

### `GS v 0` takes bytes per row, not dots

This one costs you a printer that seems dead. The `xL`/`xH` fields are the
**byte** width of a row, not the dot width. Pass 1200 dots where it wanted 150
bytes and the printer waits forever for the rest of a row that never arrives. It
then swallows everything you send — silently, at full USB speed, roughly
500 kB/s — and prints nothing until it is power-cycled.

If your printer accepts data at full rate and does nothing at all, this is why.

### There is no gap sensor

`GS FF` and plain `FF` both do nothing. Not "seek to the next gap" — literally
nothing: with no print data queued, the media does not move at all, and after a
short job the printer feeds only the rows it printed.

So the printer advances **exactly the rows it is sent**, and the only alignment
it ever does is when you load media. A job must therefore be exactly one label
**pitch** long. If it is even a few dots short, the image walks up the label a
little on every job until the top of it prints on the next label. This is a very
confusing symptom if you assume a gap sensor exists, because it looks
intermittent: fine for two or three labels, then eating the top.

Measure the pitch as the distance from the top edge of one label to the top edge
of the next — label height plus the gap to the perforation. At 300 dpi that is
`pitch_mm * 300 / 25.4` rows, and that number goes *after* `PRINT` in the
`GS v 0` header.

### The tear bar is not the print head

On load, the printer aligns the label edge to the **tear bar**, which sits some
millimetres downstream of the print head. So every job begins printing slightly
before the label starts, and content at the top of the canvas lands on the
backing. Compensate by shifting content down by the head-to-tear-bar distance
(`head_offset_mm`).

Measure it: print a bar on the very first row of a job and see how far above the
label's top edge it appears.

### Media must be the right way up

Thermal stock only prints on the coated side. Loaded upside down you get
perfectly blank labels, no error, no warning. Check this before you conclude
the printer is broken.

### The vendor driver is a dead end for this unit

The supplied macOS package contains one CUPS filter (`rastertoZing`) and one PPD.
The filter is a Mach-O binary that emits **ZPL**, so it cannot help a printer
that ignores ZPL. Its PPD is still useful documentation: 300 dpi, 8-bit grey
raster in, 4.25 in maximum media width.

---

## Requirements

- CUPS
- Python 3
- `pdftoppm` from poppler (`poppler-utils` on Debian/Ubuntu)

## Install

```bash
sudo ./install.sh                        # filter + PPD + config
lpinfo -v | grep -i usb                  # find your device URI
sudo ./install.sh 'usb://...' Zing       # or create the queue in one step
```

Or by hand:

```bash
sudo install -o root -g root -m 755 zing-escpos "$(cups-config --serverbin)/filter/zing-escpos"
sudo cp zing-escpos.conf.example /etc/zing-escpos.conf      # then edit
sudo lpadmin -p Zing -E -v 'usb://...' -P ZingEscPos.ppd -o printer-is-shared=true
```

Test it:

```bash
lp -d Zing some-file.pdf
```

If nothing comes out, read [Debugging](#debugging) before changing anything.

## Configure it

Copy `zing-escpos.conf.example` to `/etc/zing-escpos.conf` and set your stock.
Everything is in millimetres; the only number that usually needs changing is
`pitch_mm`.

| Key | Meaning |
|---|---|
| `dpi` | Head resolution. 300 on every unit seen. |
| `head_dots` | Head width in dots. 1200 = 101.6 mm at 300 dpi. |
| `label_width_mm` / `label_height_mm` | The label itself, not the backing. |
| `pitch_mm` | Label plus gap to the perforation. **The important one.** |
| `head_offset_mm` | Tear bar to print head. |
| `margin_mm` | Blank border kept inside the label. |
| `continuous` | `1` for a continuous roll: crop each page to its ink, fill the width, feed only its length. |
| `tail_feed_mm` | Blank paper fed after the content (default 0). On a continuous roll, set it to the head-to-tear-bar distance. |
| `max_dpi` | Render ceiling, however small the page. |
| `layout` | `full` (one page per label) or `half` (two pages per label). |

Point `ZING_ESCPOS_CONFIG` at a different file to override the location.

Wrong `pitch_mm` is the single most common way to get drift, and it looks like a
mechanical fault rather than a config error.

## 50 mm continuous roll

For a 50 mm wide roll of plain thermal paper (no labels, no gaps, tear it off), copy
`zing-escpos.conf.50mm.example` to `/etc/zing-escpos.conf` instead. The paper must be loaded
centred, which is what the filter assumes.

That config sets `continuous = 1`. Each page is cropped to its ink, scaled so it fills the full
printable width, and the job is exactly as long as the result, so a 100 x 150 mm shipping label
prints about 50 x 85 mm, the right way along the roll. Then `tail_feed_mm` of blank paper is fed
so the strip stops past the tear bar and can be torn off. The page size chosen in a print dialog
does not matter much, because the crop rescales whatever arrives; 100 x 150 mm keeps clients from
shrinking the page first.

## Web page (optional)

`zing-web` is a small LAN page that sits next to the queue: switch between the
`labels-100x150` and `roll-50mm` presets, edit the geometry, print a test page sized to
the current stock, and see how much paper recent jobs used (the filter logs one
`zing-escpos: N labels, X mm` line per job). Standard library only.

```bash
sudo install -m 755 zing-web /usr/local/bin/zing-web
sudo install -m 644 zing-web.service /etc/systemd/system/zing-web.service
sudo systemctl daemon-reload && sudo systemctl enable --now zing-web
# then browse to http://PRINTSERVER:8631/
```

It runs as root (it writes `/etc/zing-escpos.conf` and reads the CUPS log), so it has no
login but only answers clients inside `ZING_WEB_ALLOW` (default loopback and
`192.168.0.0/16`) and refuses cross-origin POSTs. Every save is validated against the
filter's own geometry checks and keeps the previous file as `/etc/zing-escpos.conf.prev`.
Do not expose it beyond the LAN.

## Two pages on one label

By default each page gets its own label. With `layout = half`, two pages share
one label instead: page 1 in the top half, page 2 in the bottom.

```bash
lp -d Zing -o zingLayout=half two-page.pdf     # one label, two halves
lp -d Zing -o number-up=2 two-page.pdf         # the same thing, standard option
lp -d Zing two-page.pdf                        # two labels, one page each
```

`number-up` is deliberately honoured: it is the ordinary "pages per sheet" option
that every client exposes, including macOS's Layout dialog, where a
printer-specific option such as `zingLayout` often is not offered at all. If both
are given, `zingLayout` wins.

It has to work this way. The printer has no gap sensor, so it advances exactly
what it is sent — two halves can only share a label if they arrive in the same
job. Half mode halves the height each page may use, so both pages are scaled
down to fit: a 100 × 150 mm page renders at about 135 dpi instead of 278.

Each page is turned a quarter turn to fill its half. A half slot is wide and
short (about 100 × 57 mm), so a portrait page left upright has to shrink to the
slot's height and uses less than half the label's width. Turned sideways it fills
the slot, which is the difference between a legible label and a stamp in the
middle of one. A page is only ever rotated when its orientation disagrees with
the slot it has to fill.

The halves are stacked, not side by side, because the tear bar and the 104 mm
backing make a side-by-side layout impossible to register reliably.

An odd page count leaves the last label's bottom half blank.

## Clients

No driver is needed anywhere. The queue does the work.

**Linux**

```bash
lpadmin -p Zing -E -v ipp://PRINTSERVER:631/printers/Zing -m everywhere
```

**macOS**

```bash
lpadmin -p Zing -E -v ipp://PRINTSERVER:631/printers/Zing -m everywhere
```

macOS has removed raw queues; driverless IPP is the route. If the queue is
mounted as a shared printer over Bonjour, macOS may also auto-discover it and
offer a second identical entry — same printer, same queue, pick either.

**Windows**

Add a printer by URL: `http://PRINTSERVER:631/printers/Zing`. Anything that sends
PDF or PostScript is converted server-side. There is deliberately no native
Windows driver: IPP already works and a signed driver would add nothing.

**iOS / Android / ChromeOS**

Pick the shared printer from the print dialog. AirPrint sends PDF, which is
exactly what the filter wants.

## Debugging

Work down this list; each step rules out a layer.

1. **Blank labels?** Media is upside down. This is the most common cause by far.
2. **Nothing at all, ever?** Confirm it prints its own self-test (usually hold the
   feed button on power-up). If it cannot print that, it is hardware or media.
3. **Accepts data at ~500 kB/s and prints nothing?** The parser is wedged, usually
   by a malformed `GS v 0` header. Power-cycle the printer.
4. **Prints, but the top is on the next label?** `pitch_mm` is wrong. See above.
5. **Prints, but the top is on the backing?** `head_offset_mm` is too small.
6. **Prints, but cut off at an edge?** Increase `margin_mm`.

Print a labelled raster straight at the device to take CUPS out of the picture:

```bash
sudo cupsdisable Zing
sudo tee /dev/usb/lp0 < some-escpos-raster.bin
sudo cupsenable Zing
```

The filter renders each job into a temporary directory and removes it on both success
and failure.

> **USB warning.** On some hosts, plugging or unplugging a USB device can hang the
> machine below the kernel's lockup detectors. If that is your box, disconnect the
> printer with the host shut down. The same applies to power-cycling the printer to
> clear a wedged parser.

## Limitations

- **One page per label.** Multi-page jobs print one label per page; there is no
  automatic page splitting.
- **Pages are scaled to fit, not cropped.** A page with a different aspect ratio
  to the label is fitted with white margins.
- **No status reporting.** Paper-out, lid-open and a wedged parser all look the
  same from the host. Paper is the only signal.
- **The source page decides the scale, not the PPD.** The filter reads the PDF's
  page box and fits that to the label. Choosing a different `PageSize` in a print
  dialog changes the client's own layout, but does not resize the output here.
- **`pitch_mm` must match your stock.** There is no gap sensor to correct drift.
- **Tested on one unit.** The protocol behaviour above is consistent across the
  Rongta `0fe6:811e` family, but the geometry values ship defaulted to the stock
  this was developed against. If your label measures differently, change the
  config, not the code.

## Files

| File | Purpose |
|---|---|
| `zing-escpos` | The CUPS filter. PDF in, ESC/POS raster out. |
| `ZingEscPos.ppd` | PPD: page sizes, 300 dpi, points CUPS at the filter. |
| `zing-escpos.conf.example` | Stock geometry, documented. |
| `install.sh` | Installs the filter, config and optionally the queue. |
| `tests/test_zing_escpos.py` | Pins the failures above so they cannot regress. |

## Licence

MIT. See `LICENSE`.
