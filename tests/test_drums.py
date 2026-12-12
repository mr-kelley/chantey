"""Notated percussion: each drum reaches the MIDI export as its own key.

music21's MusicXML reader keeps only a part's first <midi-instrument> and
ignores each note's <instrument>, so a whole kit played as one key; its
writer keeps one <score-instrument> per instrument class, so an ingested
canonical file lost the kit. The scores are built here in code."""

from __future__ import annotations

import collections
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from music21 import midi

from chantey import renderer
from chantey.cli import main
from chantey.convert import expand_repeats
from chantey.scoreio import load_score
from chantey.sfzengine import write_part_midis

# drum -> (GM key, display-step, display-octave, notehead)
DR = {
    "kick": (36, "F", 4, None),
    "snare": (38, "C", 5, None),
    "hhc": (42, "G", 5, "x"),
    "hho": (46, "G", 5, "circle-x"),  # the same line as the closed hat
    "crash": (49, "A", 5, "x"),
    "tomhi": (47, "E", 5, None),
    "tommid": (45, "D", 5, None),
    "tomflr": (41, "A", 4, None),
}
NAMES = {
    "kick": "Bass Drum 1",
    "snare": "Acoustic Snare",
    "hhc": "Closed Hi-Hat",
    "hho": "Open Hi-Hat",
    "crash": "Crash Cymbal 1",
    "tomhi": "Hi-Mid Tom",
    "tommid": "Low-Mid Tom",
    "tomflr": "Low Floor Tom",
}
# one entry per eighth: the drums struck together
BAR1 = [
    ["crash", "kick"],
    ["hhc"],
    ["hhc", "snare"],
    ["hhc"],
    ["hhc", "kick"],
    ["hhc", "kick"],
    ["hhc", "snare"],
    ["hho"],
]
BAR2 = [
    ["hhc", "kick"],
    ["hhc"],
    ["hhc", "snare"],
    ["hhc"],
    ["tomhi"],
    ["tomhi"],
    ["tommid"],
    ["tomflr"],
]


def _note(drum, chord, mode, voice="1", instrument=True):
    key, step, octv, head = DR[drum]
    out = ["<note>"]
    if chord:
        out.append("<chord/>")
    if mode == "pitched":
        names = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
        n = names[key % 12]
        alter = "<alter>1</alter>" if "#" in n else ""
        out.append(f"<pitch><step>{n[0]}</step>{alter}<octave>{key // 12 - 1}</octave></pitch>")
    else:
        out.append(
            f"<unpitched><display-step>{step}</display-step>"
            f"<display-octave>{octv}</display-octave></unpitched>"
        )
    out.append("<duration>1</duration>")
    if mode == "unpitched" and instrument:
        out.append(f'<instrument id="P1-{drum}"/>')
    out.append(f"<voice>{voice}</voice><type>eighth</type>")
    if head and mode != "pitched":
        out.append(f"<notehead>{head}</notehead>")
    out.append("</note>")
    return "".join(out)


def _score(mode, bars=None, without_instrument=()):
    """`mode`: "unpitched" (a kit: one <score-instrument> and <midi-instrument> per
    drum, each note naming its <instrument>), "bare" (display positions only) or
    "pitched" (ordinary notes at the kit's keys). `bars` replaces the bar bodies;
    `without_instrument` lists (bar, note) indexes whose <instrument> is left out."""
    pi = ['<score-part id="P1"><part-name>Drums</part-name>']
    if mode == "unpitched":
        for d, n in NAMES.items():
            pi.append(
                f'<score-instrument id="P1-{d}"><instrument-name>{n}</instrument-name>'
                "</score-instrument>"
            )
        for d in NAMES:
            pi.append(
                f'<midi-instrument id="P1-{d}"><midi-channel>10</midi-channel>'
                f"<midi-program>1</midi-program><midi-unpitched>{DR[d][0] + 1}</midi-unpitched>"
                "<volume>80</volume></midi-instrument>"
            )
    pi.append("</score-part>")
    clef = (
        "<clef><sign>F</sign><line>4</line></clef>"
        if mode == "pitched"
        else "<clef><sign>percussion</sign></clef>"
    )
    head = (
        "<attributes><divisions>2</divisions><key><fifths>0</fifths></key>"
        f"<time><beats>4</beats><beat-type>4</beat-type></time>{clef}</attributes>"
        '<direction placement="above"><direction-type><metronome>'
        "<beat-unit>quarter</beat-unit><per-minute>100</per-minute></metronome>"
        '</direction-type><sound tempo="100"/></direction>'
    )
    if bars is None:
        bars = []
        for bi, bar in enumerate((BAR1, BAR2)):
            body, k = [], 0
            for slot in bar:
                for j, d in enumerate(slot):
                    body.append(_note(d, j > 0, mode, instrument=(bi, k) not in without_instrument))
                    k += 1
            bars.append("".join(body))
    measures = "".join(
        f'<measure number="{i}">{head if i == 1 else ""}{b}</measure>'
        for i, b in enumerate(bars, start=1)
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 4.0 Partwise//EN" '
        '"http://www.musicxml.org/dtds/partwise.dtd">\n'
        f'<score-partwise version="4.0"><work><work-title>drums-{mode}</work-title></work>'
        f"<part-list>{''.join(pi)}</part-list>"
        f'<part id="P1">{measures}</part></score-partwise>\n'
    )


def _expected(bars=(BAR1, BAR2)):
    """(tick, sorted keys) per onset, at music21's 10080 ticks per quarter."""
    out, tick = [], 0
    for bar in bars:
        for slot in bar:
            out.append((tick, sorted(DR[d][0] for d in slot)))
            tick += 5040
    return out


def _onsets(path: Path, tmp_path: Path):
    """The keys render's MIDI export sends (render() up to write_part_midis):
    (tick, sorted keys) per onset, and the set of channels."""
    score = load_score(path)
    expanded, _ = expand_repeats(score)
    expanded = renderer._without_chord_symbols(expanded, score)
    expanded = expanded.toSoundingPitch()
    out = tmp_path / "midi"
    out.mkdir()
    write_part_midis(expanded, out)
    mf = midi.MidiFile()
    mf.open(str(out / "score.mid"))
    mf.read()
    mf.close()
    assert mf.ticksPerQuarterNote == 10080
    at: dict[int, list[int]] = collections.defaultdict(list)
    channels = set()
    for track in mf.tracks:
        tick = 0
        for e in track.events:
            if e.isDeltaTime():
                tick += e.time
            elif e.type == midi.ChannelVoiceMessages.NOTE_ON and e.velocity:
                at[tick].append(e.pitch)
                channels.add(e.channel)
    return [(t, sorted(at[t])) for t in sorted(at)], channels


def _write(tmp_path, text, name="drums.musicxml"):
    path = tmp_path / name
    path.write_text(text)
    return path


def test_render_sends_each_drum_on_its_own_key(tmp_path):
    onsets, channels = _onsets(_write(tmp_path, _score("unpitched")), tmp_path)
    assert onsets == _expected()  # crash + kick: 36 and 49 once each, not 36 twice
    assert channels == {10}


def test_render_sends_the_same_keys_as_the_pitched_route(tmp_path):
    unpitched, _ = _onsets(_write(tmp_path, _score("unpitched"), "u.musicxml"), tmp_path)
    (tmp_path / "midi").rename(tmp_path / "midi-u")
    pitched, _ = _onsets(_write(tmp_path, _score("pitched"), "p.musicxml"), tmp_path)
    assert unpitched == pitched
    keys = collections.Counter(k for _, ks in unpitched for k in ks)
    assert keys == {36: 4, 38: 3, 41: 1, 42: 10, 45: 1, 46: 1, 47: 2, 49: 1}


def test_ingest_keeps_the_kit_for_render(tmp_path):
    src = _write(tmp_path, _score("unpitched"))
    out = tmp_path / "canonical.musicxml"
    assert main(["ingest", str(src), "-o", str(out)]) == 0
    root = ET.parse(out).getroot()
    part = root.find("part-list/score-part")
    assert [e.get("id") for e in part.findall("score-instrument")] == [f"P1-{d}" for d in NAMES]
    assert [e.findtext("midi-unpitched") for e in part.findall("midi-instrument")] == [
        str(DR[d][0] + 1) for d in NAMES
    ]
    refs = [n.find("instrument").get("id") for n in root.iter("note")]
    assert refs == [f"P1-{d}" for bar in (BAR1, BAR2) for slot in bar for d in slot]
    onsets, _ = _onsets(out, tmp_path)
    assert onsets == _expected()


def test_ingest_twice_keeps_the_kit(tmp_path):
    src = _write(tmp_path, _score("unpitched"))
    once, twice = tmp_path / "once.musicxml", tmp_path / "twice.musicxml"
    assert main(["ingest", str(src), "-o", str(once)]) == 0
    assert main(["ingest", str(once), "-o", str(twice)]) == 0

    def body(p):  # music21 stamps the date and gives its own instruments random ids
        return re.sub(r'<encoding-date>[^<]*|id="I[0-9a-f]{32}"', "", p.read_text())

    assert body(once) == body(twice)
    refs = [n.find("instrument").get("id") for n in ET.parse(twice).getroot().iter("note")]
    assert refs == [f"P1-{d}" for bar in (BAR1, BAR2) for slot in bar for d in slot]


def test_kit_notes_in_two_voices(tmp_path):
    # hands in voice 1, feet in voice 2 after a <backup>, as notation software writes a kit
    hands = [["crash"], ["hhc"], ["snare", "hhc"], ["hhc"], ["hhc"], ["hhc"], ["snare"], ["hho"]]
    feet = [["kick"], None, None, None, ["kick"], ["kick"], None, None]
    body = []
    for slot in hands:
        body += [_note(d, j > 0, "unpitched", voice="1") for j, d in enumerate(slot)]
    body.append("<backup><duration>8</duration></backup>")
    for slot in feet:
        body.append(
            _note("kick", False, "unpitched", voice="2")
            if slot
            else "<note><rest/><duration>1</duration><voice>2</voice><type>eighth</type></note>"
        )
    onsets, _ = _onsets(_write(tmp_path, _score("unpitched", bars=["".join(body)])), tmp_path)
    merged = [sorted(DR[d][0] for d in h + (f or [])) for h, f in zip(hands, feet, strict=True)]
    assert onsets == [(i * 5040, keys) for i, keys in enumerate(merged)]


def test_a_note_without_an_instrument_keeps_the_parts_key(tmp_path):
    # bar 1's second note (the first closed hat) names no <instrument>: as today,
    # it takes the part's first <midi-instrument> (the kick, 36)
    path = _write(tmp_path, _score("unpitched", without_instrument={(0, 2)}))
    onsets, _ = _onsets(path, tmp_path)
    want = _expected()
    want[1] = (5040, [36])
    assert onsets == want


def test_bare_unpitched_is_unchanged(tmp_path):
    # no MIDI instrument data: every note on music21's default key 60, as before
    onsets, channels = _onsets(_write(tmp_path, _score("bare")), tmp_path)
    assert [ks for _, ks in onsets] == [[60] * len(ks) for _, ks in _expected()]
    assert channels == {10}


@pytest.mark.parametrize("mode", ["pitched", "bare"])
def test_ingest_without_a_kit_writes_as_music21_does(tmp_path, mode):
    from music21 import converter

    src = _write(tmp_path, _score(mode))
    out = tmp_path / "canonical.musicxml"
    assert main(["ingest", str(src), "-o", str(out)]) == 0
    plain = converter.parse(str(src))
    plain.metadata.composer = ""
    ref = Path(plain.write("musicxml", fp=str(tmp_path / "plain.musicxml")))

    def body(p):
        return re.sub(r'<encoding-date>[^<]*|id="[^"]*"', "", p.read_text())

    assert body(out) == body(ref)


def test_pairing_refuses_a_display_mismatch():
    from music21 import note

    from chantey import drumkit

    xml = [("G", 5, "P1-hhc"), ("C", 5, "P1-snare")]
    ok = [note.Unpitched(displayName="G5"), note.Unpitched(displayName="C5")]
    swapped = [note.Unpitched(displayName="C5"), note.Unpitched(displayName="G5")]
    assert drumkit.pair(xml, ok) == list(zip(ok, ["P1-hhc", "P1-snare"], strict=True))
    assert drumkit.pair(xml, swapped) is None
    assert drumkit.pair(xml, ok[:1]) is None
    an_octave_off = [note.Unpitched(displayName="G4"), note.Unpitched(displayName="C5")]
    assert drumkit.pair(xml, an_octave_off) is None


def test_kit_voices_interleaved_in_the_file(tmp_path):
    # voice 1 (beats 1-2), back to voice 2 (beats 1-4), back to voice 1 (beats 3-4)
    def v1(drums):
        return "".join(_note(d, False, "unpitched", voice="1") for d in drums)

    body = (
        v1(["hhc", "hhc", "hhc", "hhc"])
        + "<backup><duration>4</duration></backup>"
        + "".join(_note(d, False, "unpitched", voice="2") for d in ["kick"] * 8)
        + "<backup><duration>4</duration></backup>"
        + v1(["snare", "snare", "snare", "snare"])
    )
    onsets, _ = _onsets(_write(tmp_path, _score("unpitched", bars=[body])), tmp_path)
    assert onsets == [(i * 5040, sorted([36, 42 if i < 4 else 38])) for i in range(8)]


def test_a_one_drum_part_writes_as_music21_does(tmp_path):
    from music21 import converter

    text = _score("unpitched")
    one = re.sub(r'<midi-instrument id="P1-(?!kick)[^"]*">.*?</midi-instrument>', "", text)
    assert one.count("<midi-instrument") == 1
    src = _write(tmp_path, one)
    out = tmp_path / "canonical.musicxml"
    assert main(["ingest", str(src), "-o", str(out)]) == 0
    plain = converter.parse(str(src))
    plain.metadata.composer = ""
    ref = Path(plain.write("musicxml", fp=str(tmp_path / "plain.musicxml")))

    def body(p):
        return re.sub(r'<encoding-date>[^<]*|id="[^"]*"', "", p.read_text())

    assert body(out) == body(ref)


PIANO = (
    '<score-part id="P0"><part-name>Piano</part-name></score-part>',
    '<part id="P0"><measure number="1"><attributes><divisions>2</divisions>'
    "<time><beats>4</beats><beat-type>4</beat-type></time><staves>2</staves>"
    '<clef number="1"><sign>G</sign><line>2</line></clef>'
    '<clef number="2"><sign>F</sign><line>4</line></clef></attributes>'
    "<note><pitch><step>C</step><octave>5</octave></pitch><duration>8</duration>"
    "<voice>1</voice><type>whole</type><staff>1</staff></note>"
    "<backup><duration>8</duration></backup>"
    "<note><pitch><step>C</step><octave>3</octave></pitch><duration>8</duration>"
    "<voice>5</voice><type>whole</type><staff>2</staff></note>"
    "</measure>{more}</part>",
)


def test_a_kit_beside_a_two_staff_piano(tmp_path):
    text = _score("unpitched")
    more = (
        '<measure number="2"><note><rest/><duration>8</duration><voice>1</voice></note></measure>'
    )
    text = text.replace("<part-list>", "<part-list>" + PIANO[0]).replace(
        '<part id="P1">', PIANO[1].format(more=more) + '<part id="P1">'
    )
    src = _write(tmp_path, text)
    out = tmp_path / "canonical.musicxml"
    assert main(["ingest", str(src), "-o", str(out)]) == 0
    root = ET.parse(out).getroot()
    drums = [p for p in root.findall("part") if p.find(".//unpitched") is not None]
    assert len(root.findall("part")) == 2 and len(drums) == 1
    refs = [n.find("instrument").get("id") for n in drums[0].iter("note")]
    assert refs == [f"P1-{d}" for bar in (BAR1, BAR2) for slot in bar for d in slot]
    onsets, _ = _onsets(out, tmp_path)
    drum_onsets = [(t, [k for k in ks if k not in (48, 72)]) for t, ks in onsets]
    assert [o for o in drum_onsets if o[1]] == _expected()


def test_ingest_writes_instrument_after_duration(tmp_path):
    src = _write(tmp_path, _score("unpitched"))
    out = tmp_path / "canonical.musicxml"
    assert main(["ingest", str(src), "-o", str(out)]) == 0
    for n in ET.parse(out).getroot().iter("note"):
        tags = [e.tag for e in n]
        assert tags[tags.index("instrument") - 1] == "duration"
