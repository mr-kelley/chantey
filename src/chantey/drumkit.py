"""Notated percussion: each drum of a kit on its own MIDI key.

A kit part in MusicXML lists its drums in the <score-part>: a
<score-instrument> and a <midi-instrument> with a <midi-unpitched> key for
each. Each <note> names its drum with <instrument id>. music21's reader keeps
only the part's first <midi-instrument> and ignores the notes' <instrument>,
so the whole kit plays as one key. Its writer keeps one <score-instrument>
per instrument class, so a canonical file written from that loses the kit
(verified against music21 10.5.0 and 10.5.2).

`apply_kits` reads the kit back from the file and gives each unpitched note
its drum (`storedInstrument`), which music21's MIDI export already honours.
`canonical_bytes` writes a score through music21's own exporter, then puts
the kit and the notes' <instrument> back.

Notes are matched to the file's <unpitched> notes in order (measure, voice,
document order), and every pair must have the same display position. When
the counts or any position differ, the part is left as music21 read it.
Parts of two or more staves, and parts with fewer than two
<midi-instrument>s, are left alone. A part with no MIDI instrument data is
never guessed from display positions."""

from __future__ import annotations

import copy
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from music21 import instrument, note, percussion, stream
from music21.musicxml import m21ToXml

KIT_ATTR = "_chantey_kit"

# <note> children that come before <instrument> (MusicXML 4.0)
_BEFORE_INSTRUMENT = {"grace", "cue", "chord", "pitch", "unpitched", "rest", "duration", "tie"}
# <score-part> children that come before <score-instrument>
_BEFORE_SCORE_INSTRUMENT = {
    "identification",
    "part-link",
    "part-name",
    "part-name-display",
    "part-abbreviation",
    "part-abbreviation-display",
    "group",
}


@dataclass
class Kit:
    elements: list[ET.Element]  # the source's <score-instrument>s and <midi-instrument>s
    drums: dict[str, instrument.UnpitchedPercussion]  # by instrument id


def xml_root(path: Path | str) -> ET.Element:
    """The score element of a .musicxml/.xml file or of an .mxl archive."""
    path = Path(path)
    if path.suffix.lower() != ".mxl":
        return ET.parse(path).getroot()
    with zipfile.ZipFile(path) as z:
        name = None
        if "META-INF/container.xml" in z.namelist():
            for el in ET.fromstring(z.read("META-INF/container.xml")).iter():
                if el.tag.endswith("rootfile") and el.get("full-path"):
                    name = el.get("full-path")
                    break
        if name is None:
            name = next(
                n
                for n in z.namelist()
                if not n.startswith("META-INF/") and n.endswith((".xml", ".musicxml"))
            )
        return ET.fromstring(z.read(name))


def read_kit(score_part: ET.Element | None) -> Kit | None:
    if score_part is None:
        return None
    midi_instruments = score_part.findall("midi-instrument")
    if len(midi_instruments) < 2:  # one drum: music21 already plays its key
        return None
    names = {
        si.get("id"): si.findtext("instrument-name")
        for si in score_part.findall("score-instrument")
    }
    drums: dict[str, instrument.UnpitchedPercussion] = {}
    for mi in midi_instruments:
        iid = mi.get("id")
        try:
            key = int((mi.findtext("midi-unpitched") or "").strip()) - 1
            channel = int((mi.findtext("midi-channel") or "10").strip()) - 1
        except ValueError:
            continue
        if iid is None or not 0 <= key <= 127:
            continue
        drum = instrument.UnpitchedPercussion()
        drum.instrumentId = iid
        drum.instrumentName = names.get(iid)
        drum.percMapPitch = key
        drum.midiChannel = channel if 0 <= channel <= 15 else 9
        drums[iid] = drum
    if not drums:
        return None
    elements = [
        _bare(copy.deepcopy(e))
        for e in score_part
        if e.tag in ("score-instrument", "midi-instrument")
    ]
    return Kit(elements=elements, drums=drums)


def _bare(el: ET.Element) -> ET.Element:
    """Whitespace-only text and tails dropped, for music21's re-indenting."""
    for e in el.iter():
        if e.text is not None and not e.text.strip():
            e.text = None
        if e.tail is not None and not e.tail.strip():
            e.tail = None
    return el


def xml_notes(part: ET.Element) -> list[tuple[str | None, int | None, str | None, ET.Element]]:
    """(display-step, display-octave, instrument id, element) for each
    <unpitched> note: by measure, then voice (first appearance), then document order."""
    out = []
    for m in part.findall("measure"):
        voices: dict[str, list] = {}
        for n in m.findall("note"):
            up = n.find("unpitched")
            if up is None:
                continue
            octave = up.findtext("display-octave")
            ref = n.find("instrument")
            voices.setdefault((n.findtext("voice") or "1").strip(), []).append(
                (
                    up.findtext("display-step"),
                    int(octave) if octave and octave.strip().isdigit() else None,
                    ref.get("id") if ref is not None else None,
                    n,
                )
            )
        for v in voices.values():
            out += v
    return out


def m21_notes(part: stream.Stream) -> list[note.Unpitched]:
    """The part's unpitched notes, chord members included: by measure, then
    voice, then the order music21 holds them."""
    out: list[note.Unpitched] = []
    for m in part.getElementsByClass(stream.Measure):
        for holder in [m, *m.voices]:
            for el in holder.notes:
                if isinstance(el, percussion.PercussionChord):
                    out += [n for n in el.notes if isinstance(n, note.Unpitched)]
                elif isinstance(el, note.Unpitched):
                    out.append(el)
    return out


def pair(xml: Sequence[tuple], notes: Sequence[note.Unpitched]):
    """[(note, instrument id)] when the counts and every display position
    match (a position the file leaves out is not compared); else None."""
    if len(xml) != len(notes):
        return None
    for (step, octave, *_), n in zip(xml, notes, strict=True):
        if step is not None and n.displayStep != step:
            return None
        if octave is not None and n.displayOctave != octave:
            return None
    return [(n, x[2]) for x, n in zip(xml, notes, strict=True)]


def _staves(part: ET.Element) -> int:
    return max(
        (int(s.text) for s in part.iter("staves") if s.text and s.text.strip().isdigit()), default=1
    )


def apply_kits(score: stream.Score, path: Path | str) -> None:
    """Give each kit note read from `path` its drum; mark its part with the kit."""
    try:
        root = xml_root(path)
    except (ET.ParseError, OSError, KeyError, StopIteration, zipfile.BadZipFile):
        return
    if root.tag != "score-partwise":
        return
    xml_parts = root.findall("part")
    staves = [_staves(p) for p in xml_parts]
    m21_parts = list(score.parts)
    if sum(staves) != len(m21_parts):
        return
    score_parts = {sp.get("id"): sp for sp in root.iter("score-part")}
    at = 0
    for xp, n_staves in zip(xml_parts, staves, strict=True):
        part = m21_parts[at]
        at += n_staves
        if n_staves != 1:
            continue
        kit = read_kit(score_parts.get(xp.get("id")))
        if kit is None:
            continue
        pairs = pair(xml_notes(xp), m21_notes(part))
        if pairs is None:
            continue
        hit = False
        for n, iid in pairs:
            drum = kit.drums.get(iid) if iid is not None else None
            if drum is not None:
                n.storedInstrument = drum
                hit = True
        if hit:
            setattr(part, KIT_ATTR, kit)


def has_kits(score: stream.Score) -> bool:
    return any(getattr(p, KIT_ATTR, None) is not None for p in score.parts)


def canonical_bytes(score: stream.Score) -> bytes:
    """What `score.write("musicxml")` writes, with each kit put back."""
    exporter = m21ToXml.GeneralObjectExporter(score)
    copied = exporter.fromGeneralObject(score)  # the copy, notation made, as write() does
    sx = m21ToXml.ScoreExporter(copied, makeNotation=exporter.makeNotation)
    root = sx.parse()
    joined = {id(p) for g in sx.groupsToJoin for p in g.getSpannedElements()[1:]}
    written = [p for p in copied.parts if id(p) not in joined]
    xml_parts = root.findall("part")
    if len(written) == len(xml_parts):
        score_parts = {sp.get("id"): sp for sp in root.iter("score-part")}
        for part, xp in zip(written, xml_parts, strict=True):
            kit = getattr(part, KIT_ATTR, None)
            if kit is not None:
                _restore(kit, part, xp, score_parts.get(xp.get("id")))
    return sx.asBytes()


def _restore(kit: Kit, part: stream.Stream, xp: ET.Element, sp: ET.Element | None) -> None:
    xml = xml_notes(xp)
    notes = m21_notes(part)
    if sp is None or pair(xml, notes) is None:
        return
    old = [e for e in sp if e.tag in ("score-instrument", "midi-instrument")]
    if old:
        at = list(sp).index(old[0])
    else:
        at = max((i + 1 for i, e in enumerate(sp) if e.tag in _BEFORE_SCORE_INSTRUMENT), default=0)
    for e in old:
        sp.remove(e)
    for i, e in enumerate(kit.elements):
        sp.insert(at + i, copy.deepcopy(e))
    for (*_, el), n in zip(xml, notes, strict=True):
        for ref in el.findall("instrument"):
            el.remove(ref)
        drum = n.storedInstrument
        iid = getattr(drum, "instrumentId", None)
        if iid is None or iid not in kit.drums:
            continue
        at = max((i + 1 for i, e in enumerate(el) if e.tag in _BEFORE_INSTRUMENT), default=0)
        el.insert(at, ET.Element("instrument", id=iid))
