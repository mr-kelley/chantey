import copy
import shutil
from pathlib import Path

import pytest
from music21 import pitch

from chantey.cli import main
from chantey.deps import Deps

from .conftest import build_score, make_mxl, write_musicxml


class FakeProc:
    returncode = 0
    stdout = ""
    stderr = ""


def fake_deps(tmp_path, mxl_source: Path | None = None):
    """All binaries 'installed'; run() side-effects create the output file
    each tool would have produced (vaultctl FakeGocryptfs pattern)."""
    sf = tmp_path / "gm.sf2"
    sf.write_bytes(b"")
    calls: list[list[str]] = []

    def run(argv, env=None):
        calls.append(argv)
        prog = Path(argv[0]).name
        if prog == "fluidsynth":
            Path(argv[argv.index("-F") + 1]).write_bytes(b"RIFFwav")
        elif prog in ("mscore3", "hornpipe"):
            Path(argv[argv.index("-o") + 1]).write_bytes(b"out")
        elif prog == "flatpak" and mxl_source is not None:
            outdir = Path(argv[argv.index("-output") + 1])
            shutil.copy(mxl_source, outdir / "score.mxl")
        return FakeProc()

    deps = Deps(
        which=lambda name: f"/fake/bin/{name}",
        run=run,
        environ={"CHANTEY_SOUNDFONT": str(sf)},
    )
    return deps, calls


def test_info_prints_summary(score_file, capsys):
    assert main(["info", str(score_file())]) == 0
    out = capsys.readouterr().out
    assert "part 'P1': 4 measures" in out
    assert "quarter=100" in out


def test_info_keeps_dotted_tempo_beat(score_file, capsys):
    from music21 import duration, stream, tempo

    score = build_score(tempo_marks=())
    first = score.parts[0].getElementsByClass(stream.Measure).first()
    first.insert(0, tempo.MetronomeMark(number=54, referent=duration.Duration(1.5)))
    assert main(["info", str(score_file(score))]) == 0
    assert "tempos: dotted quarter=54" in capsys.readouterr().out


def test_ingest_normalizes_mxl(tmp_path, capsys):
    mxl = tmp_path / "tune.mxl"
    make_mxl(build_score(title="Tune"), mxl)
    assert main(["ingest", str(mxl)], deps=Deps()) == 0
    out = tmp_path / "tune.musicxml"
    assert out.exists()
    assert "Canonical score written" in capsys.readouterr().out
    # non-clobbering on second run
    assert main(["ingest", str(mxl)], deps=Deps()) == 1


def test_ingest_titles_from_movement_title(tmp_path, capsys):
    score = build_score(title="")
    score.metadata.title = None
    score.metadata.movementName = "Solveig's Song"
    mxl = tmp_path / "tune.mxl"
    make_mxl(score, mxl)
    assert main(["ingest", str(mxl)], deps=Deps()) == 0
    capsys.readouterr()
    assert main(["info", str(tmp_path / "tune.musicxml")]) == 0
    assert "title: Solveig's Song" in capsys.readouterr().out


TRANSPOSED_PART = """<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="4.0">
  <part-list>
    <score-part id="P1">
      <part-name>{part}</part-name>
      <score-instrument id="P1-I1"><instrument-name>{name}</instrument-name></score-instrument>
      <midi-instrument id="P1-I1"><midi-program>{program}</midi-program></midi-instrument>
    </score-part>
  </part-list>
  <part id="P1">
    <measure number="1">
      <attributes>
        <divisions>1</divisions>
        <time><beats>4</beats><beat-type>4</beat-type></time>
        <clef><sign>G</sign><line>2</line></clef>
        <transpose><diatonic>{diatonic}</diatonic><chromatic>{chromatic}</chromatic></transpose>
      </attributes>
      <note><pitch><step>C</step><octave>5</octave></pitch><duration>4</duration></note>
    </measure>
  </part>
</score-partwise>
"""


@pytest.mark.parametrize(
    "part, name, program, diatonic, chromatic",
    [
        # music21 used to write each back as its instrument's default: -2, -2, -7
        ("Clarinets in A", "Clarinet", 72, -2, -3),
        ("Trumpet in E", "Trumpet in E", 57, 2, 4),
        ("Horn 1", "Horn 1", 61, -5, -8),
    ],
)
def test_ingest_keeps_a_transposition_unlike_the_instruments_default(
    tmp_path, capsys, part, name, program, diatonic, chromatic
):
    from chantey.scoreio import load_score

    src = tmp_path / "part.xml"
    src.write_text(
        TRANSPOSED_PART.format(
            part=part, name=name, program=program, diatonic=diatonic, chromatic=chromatic
        )
    )
    assert main(["ingest", str(src), "-o", str(tmp_path / "out.musicxml")]) == 0
    written = (tmp_path / "out.musicxml").read_text()
    assert f"<diatonic>{diatonic}</diatonic>" in written
    assert f"<chromatic>{chromatic}</chromatic>" in written
    p = load_score(tmp_path / "out.musicxml").parts[0]
    assert len(p.getInstruments(recurse=True)) == 1
    assert p.getInstrument().transposition.semitones == chromatic
    assert [n.pitch.midi for n in p.toSoundingPitch().recurse().notes] == [72 + chromatic]


def test_load_score_keeps_an_instrument_change(tmp_path):
    from music21 import converter, instrument, stream

    from chantey.scoreio import load_score

    score = build_score()
    measures = score.parts[0].getElementsByClass(stream.Measure)
    measures[0].insert(0, instrument.Flute())
    measures[2].insert(0, instrument.Clarinet())  # B-flat: a transposition change
    path = tmp_path / "change.musicxml"
    write_musicxml(score, path)

    def instruments(s):
        p = s.parts[0]
        return [
            (i.getOffsetInHierarchy(p), i.transposition and i.transposition.semitones)
            for i in p.getInstruments(recurse=True)
        ]

    # instruments at different offsets are not folded: as music21 reads them
    assert instruments(load_score(path)) == instruments(converter.parse(str(path)))
    assert [t for _, t in instruments(load_score(path))] == [None, -2]


def test_ingest_pdf_runs_audiveris(tmp_path, capsys):
    mxl = tmp_path / "seed.mxl"
    make_mxl(build_score(title="Scanned"), mxl)
    deps, calls = fake_deps(tmp_path, mxl_source=mxl)
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF")
    assert main(["ingest", str(pdf)], deps=deps) == 0
    flatpak_call = calls[0]
    assert f"--filesystem={tmp_path}" in flatpak_call
    # the -output dir Audiveris writes to must be granted to the sandbox too
    outdir = flatpak_call[flatpak_call.index("-output") + 1]
    assert f"--filesystem={outdir}" in flatpak_call
    assert (tmp_path / "scan.musicxml").exists()
    err = capsys.readouterr().err
    assert "proofing pass" in err  # OMR reminder


def test_ingest_pdf_passes_omr_options(tmp_path, capsys):
    mxl = tmp_path / "seed.mxl"
    make_mxl(build_score(title="Scanned"), mxl)
    deps, calls = fake_deps(tmp_path, mxl_source=mxl)
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF")
    beam = "org.audiveris.omr.sheet.ScaleBuilder.beamMaxFraction=0.7"
    argv = ["ingest", str(pdf), "--omr-option", beam, "--omr-option", "k=v"]
    assert main(argv, deps=deps) == 0
    flatpak_call = calls[0]
    i = flatpak_call.index("-option")
    assert flatpak_call[i : i + 4] == ["-option", beam, "-option", "k=v"]


@pytest.mark.parametrize("bad", ["novalue", "=v", "-k=v", " k=v"])
def test_ingest_omr_option_must_be_key_value(tmp_path, bad):
    with pytest.raises(SystemExit) as exc:
        main(["ingest", str(tmp_path / "scan.pdf"), f"--omr-option={bad}"])
    assert exc.value.code == 2


def test_ingest_omr_option_refused_for_musicxml(tmp_path, capsys):
    mxl = tmp_path / "tune.mxl"
    make_mxl(build_score(title="Tune"), mxl)
    assert main(["ingest", str(mxl), "--omr-option", "k=v"], deps=Deps()) == 1
    assert "only to PDF input" in capsys.readouterr().err
    assert not (tmp_path / "tune.musicxml").exists()


def test_render_writes_all_outputs(score_file, tmp_path, capsys):
    score = score_file()
    deps, calls = fake_deps(tmp_path)
    assert main(["render", str(score)], deps=deps) == 0
    stem = score.with_suffix("")
    assert Path(f"{stem}.piano.wav").exists()
    assert Path(f"{stem}.synth.toml").exists()
    assert Path(f"{stem}.synth.wav").exists()
    assert Path(f"{stem}.pdf").exists()
    # the synth toml is a real hornpipe score normalized to seconds
    assert "tempo = 60" in Path(f"{stem}.synth.toml").read_text()
    # non-clobber second run
    assert main(["render", str(score)], deps=deps) == 1
    assert main(["render", str(score), "--force"], deps=deps) == 0


def test_render_voice_selection(score_file, tmp_path):
    score = score_file()
    deps, calls = fake_deps(tmp_path)
    assert main(["render", str(score), "--voice", "piano", "--no-pdf"], deps=deps) == 0
    stem = score.with_suffix("")
    assert Path(f"{stem}.piano.wav").exists()
    assert not Path(f"{stem}.synth.wav").exists()
    assert not Path(f"{stem}.pdf").exists()


def _fluidsynth_call(calls):
    return next(c for c in calls if Path(c[0]).name == "fluidsynth")


def test_render_piano_is_dry_by_default(score_file, tmp_path, capsys):
    score = score_file()
    deps, calls = fake_deps(tmp_path)
    assert main(["render", str(score), "--voice", "piano", "--no-pdf"], deps=deps) == 0
    assert _fluidsynth_call(calls)[-4:] == ["-C", "0", "-R", "0"]
    piano = f"{score.with_suffix('')}.piano.wav"
    assert f"Wrote {piano}  [fx: dry]" in capsys.readouterr().out.splitlines()


def test_render_fx_default_passes_no_effects_flags(score_file, tmp_path, capsys):
    score = score_file()
    deps, calls = fake_deps(tmp_path)
    assert main(["render", str(score), "--fx", "default"], deps=deps) == 0
    fs = _fluidsynth_call(calls)
    assert "-C" not in fs and "-R" not in fs and "-o" not in fs
    lines = capsys.readouterr().out.splitlines()
    # only the piano voice carries the fx note
    assert [ln for ln in lines if "[fx:" in ln] == [
        f"Wrote {score.with_suffix('')}.piano.wav  [fx: default]"
    ]
    assert f"Wrote {score.with_suffix('')}.synth.wav" in lines


def test_render_env_opts_appended_and_recorded(score_file, tmp_path, capsys):
    score = score_file()
    deps, calls = fake_deps(tmp_path)
    deps.environ["CHANTEY_FLUIDSYNTH_OPTS"] = "-o synth.polyphony=128"
    argv = ["render", str(score), "--voice", "piano", "--no-pdf", "--fx", "light"]
    assert main(argv, deps=deps) == 0
    fs = _fluidsynth_call(calls)
    assert fs[-3:] == ["synth.reverb.room-size=0.3", "-o", "synth.polyphony=128"]
    out = capsys.readouterr().out
    assert "[fx: light; CHANTEY_FLUIDSYNTH_OPTS: -o synth.polyphony=128]" in out


def test_render_rejects_unknown_fx(score_file, tmp_path):
    deps, _ = fake_deps(tmp_path)
    with pytest.raises(SystemExit) as exc:
        main(["render", str(score_file()), "--fx", "wet"], deps=deps)
    assert exc.value.code == 2


def test_diff_reports_changed_measures(tmp_path, capsys):
    a = build_score()
    b = copy.deepcopy(a)
    b.parts[0].measure(2).notes[0].pitch = pitch.Pitch("G4")
    pa, pb = tmp_path / "a.musicxml", tmp_path / "b.musicxml"
    write_musicxml(a, pa)
    write_musicxml(b, pb)
    assert main(["diff", str(pa), str(pb), "-v"]) == 0
    out = capsys.readouterr().out
    assert "changed measures: 2" in out
    assert "P1 (1): 2" in out


def test_diff_identical(tmp_path, capsys):
    a = build_score()
    pa, pb = tmp_path / "a.musicxml", tmp_path / "b.musicxml"
    write_musicxml(a, pa)
    write_musicxml(a, pb)
    assert main(["diff", str(pa), str(pb)]) == 0
    assert "identical scores" in capsys.readouterr().out


def test_diff_part_count_mismatch_says_no_differing_measures(tmp_path, capsys):
    a = build_score()
    b = copy.deepcopy(a)
    b.remove(b.parts[1])  # the remaining part is identical
    pa, pb = tmp_path / "a.musicxml", tmp_path / "b.musicxml"
    write_musicxml(a, pa)
    write_musicxml(b, pb)
    assert main(["diff", str(pa), str(pb)]) == 0
    captured = capsys.readouterr()
    assert "part counts differ between the two scores" in captured.err
    assert "no differing measures in the parts both scores share" in captured.out
    assert "changed measures:" not in captured.out


def test_compare_identical_writes_nothing(tmp_path, capsys):
    a = build_score()
    pa, pb = tmp_path / "a.musicxml", tmp_path / "b.musicxml"
    write_musicxml(a, pa)
    write_musicxml(a, pb)
    assert main(["compare", str(pa), str(pb)]) == 0
    assert "no comparison page" in capsys.readouterr().out
    assert not (tmp_path / "compare.html").exists()


def test_compare_writes_page_and_warns_on_missing_audio(tmp_path, capsys):
    a = build_score(title="Tune")
    b = copy.deepcopy(a)
    b.parts[0].measure(3).notes[0].pitch = pitch.Pitch("A4")
    pa, pb = tmp_path / "a.musicxml", tmp_path / "b.musicxml"
    write_musicxml(a, pa)
    write_musicxml(b, pb)
    assert main(["compare", str(pa), str(pb)]) == 0
    captured = capsys.readouterr()
    assert "changed measures: 3" in captured.out
    assert "run 'chantey render' first" in captured.err
    html = (tmp_path / "compare.html").read_text()
    assert 'data-n="3"' in html
    # non-clobber
    assert main(["compare", str(pa), str(pb)]) == 1


def test_missing_binary_is_actionable(score_file, capsys):
    deps = Deps(which=lambda name: None, run=None, environ={})
    assert main(["render", str(score_file())], deps=deps) == 1
    assert "install" in capsys.readouterr().err


def test_ingest_does_not_inject_default_composer(tmp_path, capsys):
    mxl = tmp_path / "anon.mxl"
    make_mxl(build_score(title="Anon"), mxl)
    assert main(["ingest", str(mxl)], deps=Deps()) == 0
    capsys.readouterr()
    assert main(["info", str(tmp_path / "anon.musicxml")]) == 0
    out = capsys.readouterr().out
    assert "Music21" not in out


def test_render_piano_leaves_chord_symbols_silent(score_file, tmp_path):
    import dataclasses

    from music21 import harmony, midi, stream

    score = build_score()
    score.parts[0].getElementsByClass(stream.Measure).first().insert(0, harmony.ChordSymbol("C"))
    deps, _ = fake_deps(tmp_path)
    note_ons = []

    def run(argv, env=None):
        if Path(argv[0]).name == "fluidsynth":
            mf = midi.MidiFile()
            mf.open(argv[3])
            mf.read()
            mf.close()
            note_ons.append(
                sum(
                    1
                    for e in mf.tracks[1].events
                    if e.type == midi.ChannelVoiceMessages.NOTE_ON and e.velocity
                )
            )
        return fake_run(argv, env=env)

    fake_run, deps = deps.run, dataclasses.replace(deps, run=run)
    assert main(["render", str(score_file(score)), "--voice", "piano", "--no-pdf"], deps=deps) == 0
    assert note_ons == [8]  # part 1's eight notes; the C chord symbol adds none


def test_render_plays_transposing_parts_at_sounding_pitch(score_file, tmp_path):
    import dataclasses
    import re

    from music21 import instrument, interval, midi

    score = build_score()
    clarinet = instrument.Clarinet()
    clarinet.instrumentName = "Clarinet in A"  # a name music21 reads back as in A
    clarinet.transposition = interval.Interval("m-3")
    score.parts[0].insert(0, clarinet)  # written C4/D4, sounding A3/B3
    deps, _ = fake_deps(tmp_path)
    played: list[list[int]] = []

    def run(argv, env=None):
        if Path(argv[0]).name == "fluidsynth":
            mf = midi.MidiFile()
            mf.open(argv[3])
            mf.read()
            mf.close()
            played.extend(
                sorted({e.pitch for e in t.events if e.type == midi.ChannelVoiceMessages.NOTE_ON})
                for t in mf.tracks[1:]
            )
        return fake_run(argv, env=env)

    fake_run, deps = deps.run, dataclasses.replace(deps, run=run)
    path = score_file(score)
    assert main(["render", str(path), "--voice", "both", "--no-pdf"], deps=deps) == 0
    assert played == [[57, 59], [48, 50]]  # the clarinet at sounding pitch; part 2 unchanged
    toml = (path.parent / f"{path.stem}.synth.toml").read_text()
    first_track = toml.split("[[track]]")[1]
    assert set(re.findall(r"pitch = ([\d.]+)", first_track)) == {"220.000", "246.942"}


CHORD_DYNAMICS = """<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="4.0">
  <part-list><score-part id="P1"><part-name>Piano</part-name></score-part></part-list>
  <part id="P1">
    <measure number="1">
      <attributes>
        <divisions>1</divisions>
        <time><beats>4</beats><beat-type>4</beat-type></time>
        <clef><sign>{sign}</sign>{line}</clef>
      </attributes>
      {notes}
    </measure>
  </part>
</score-partwise>
"""


def _pitched(step, octave, dyn=None, chord=False):
    attr = f' dynamics="{dyn}"' if dyn is not None else ""
    mark = "<chord/>" if chord else ""
    return (
        f"<note{attr}>{mark}<pitch><step>{step}</step><octave>{octave}</octave></pitch>"
        "<duration>1</duration><type>quarter</type></note>"
    )


def _unpitched(step, octave, dyn=None, chord=False):
    attr = f' dynamics="{dyn}"' if dyn is not None else ""
    mark = "<chord/>" if chord else ""
    return (
        f"<note{attr}>{mark}<unpitched><display-step>{step}</display-step>"
        f"<display-octave>{octave}</display-octave></unpitched>"
        "<duration>1</duration><type>quarter</type></note>"
    )


def _ingest_dynamics(tmp_path, notes, sign="G", line="<line>2</line>"):
    """Ingest a one-bar score; return each written <note>'s dynamics= (None if absent)."""
    import xml.etree.ElementTree as ET

    src = tmp_path / "chords.musicxml"
    src.write_text(CHORD_DYNAMICS.format(sign=sign, line=line, notes="".join(notes)))
    out = tmp_path / "out.musicxml"
    assert main(["ingest", str(src), "-o", str(out)]) == 0
    root = ET.parse(out).getroot()
    return [n.get("dynamics") for n in root.iter("note") if n.find("rest") is None]


def test_ingest_keeps_a_chords_written_dynamics(tmp_path):
    # music21 reads dynamics= onto each chord note, but its writer reads the
    # chord's own volume, which the reader leaves unset: the whole chord lost
    # its value in the canonical file
    notes = [
        _pitched("C", 3, "82.22"),
        _pitched("A", 3, "108.89"),
        _pitched("C", 4, "108.89", chord=True),
        _pitched("F", 4, "108.89", chord=True),
        _pitched("D", 4, "120.00"),
        _pitched("F", 4, "120.00", chord=True),
    ]
    assert _ingest_dynamics(tmp_path, notes) == [
        "82.22",
        "108.89",
        "108.89",
        "108.89",
        "120.00",
        "120.00",
    ]


def test_ingest_writes_a_mixed_chords_mean_dynamics(tmp_path):
    # music21 writes one value per chord: notes that differ get their mean
    notes = [_pitched("E", 4, "105"), _pitched("G", 4, "90", chord=True)]
    assert _ingest_dynamics(tmp_path, notes) == ["97.50", "97.50"]


def test_ingest_keeps_an_unpitched_chords_dynamics(tmp_path):
    notes = [
        _unpitched("C", 5, "100.00"),
        _unpitched("F", 4, "100.00", chord=True),
        _unpitched("G", 5, "60.00"),
    ]
    got = _ingest_dynamics(tmp_path, notes, sign="percussion", line="")
    assert got == ["100.00", "100.00", "60.00"]


def test_ingest_leaves_a_chord_without_dynamics_without(tmp_path):
    notes = [
        _pitched("E", 4),
        _pitched("G", 4, chord=True),
        _pitched("C", 4, "97.78"),
    ]
    assert _ingest_dynamics(tmp_path, notes) == [None, None, "97.78"]


def test_ingest_keeps_each_chord_notes_own_volume(tmp_path):
    from music21 import chord

    from chantey.scoreio import load_score

    notes = [_pitched("E", 4, "105"), _pitched("G", 4, "90", chord=True)]
    src = tmp_path / "chords.musicxml"
    src.write_text(CHORD_DYNAMICS.format(sign="G", line="<line>2</line>", notes="".join(notes)))
    from chantey.ingest import ingest

    result = ingest(src, tmp_path / "out.musicxml", Deps())
    c = next(x for x in result.score.recurse().notes if isinstance(x, chord.Chord))
    # the canonical write sets the chord's value; each note keeps its own
    assert [n.volume.velocity for n in c.notes] == [94, 81]
    assert c.volume.velocityScalar == pytest.approx((105 + 90) / 2 * 90 / 12700)
    back = next(
        x
        for x in load_score(tmp_path / "out.musicxml").recurse().notes
        if isinstance(x, chord.Chord)
    )
    assert [n.volume.velocity for n in back.notes] == [88, 88]  # 97.50 read back


def test_write_canonical_keeps_a_chords_own_volume(tmp_path):
    import xml.etree.ElementTree as ET

    from music21 import chord, note, stream, volume

    from chantey.scoreio import write_canonical

    c = chord.Chord([note.Note("E4"), note.Note("G4")])
    c.notes[0].volume.velocity = 40
    c.notes[1].volume.velocity = 50
    c._volume = volume.Volume(client=c, velocity=100)  # the chord's own, as set in code
    part = stream.Part([c])
    score = stream.Score([part])
    write_canonical(score, tmp_path / "out.musicxml")
    root = ET.parse(tmp_path / "out.musicxml").getroot()
    assert [n.get("dynamics") for n in root.iter("note") if n.find("rest") is None] == [
        "111.11",
        "111.11",
    ]
