"""Musical-tradition knowledge used by analysis, generators and the AI producer.

Interval sets are the commonly taught 12-tone approximations. Real performance practice
varies by region, singer and instrument (krar/masinko tunings drift from equal temperament),
so detection results are hints, not verdicts.
"""

NOTE_NAMES = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]

# Scale name -> semitone offsets from the tonic.
SCALES: dict[str, list[int]] = {
    "major": [0, 2, 4, 5, 7, 9, 11],
    "natural_minor": [0, 2, 3, 5, 7, 8, 10],
    "harmonic_minor": [0, 2, 3, 5, 7, 8, 11],
    "dorian": [0, 2, 3, 5, 7, 9, 10],
    "phrygian": [0, 1, 3, 5, 7, 8, 10],
    "mixolydian": [0, 2, 4, 5, 7, 9, 10],
    "major_pentatonic": [0, 2, 4, 7, 9],
    "minor_pentatonic": [0, 3, 5, 7, 10],
    "blues": [0, 3, 5, 6, 7, 10],
    # Ethiopian qenet (pentatonic modal systems)
    "tizita_major": [0, 2, 4, 7, 9],
    "tizita_minor": [0, 2, 3, 7, 8],
    "bati_major": [0, 4, 5, 7, 11],
    "bati_minor": [0, 3, 5, 7, 10],
    "ambassel": [0, 1, 5, 7, 8],
    "anchihoye": [0, 1, 5, 6, 9],
}

QENET = ["tizita_major", "tizita_minor", "bati_major", "bati_minor", "ambassel", "anchihoye"]

TRADITIONS_PROMPT = """\
## Musical traditions you understand

Do not force every recording into Western major/minor. Consider modal and rhythmic
systems from the music's own tradition, and say when a detection is uncertain.

### Ethiopian qenet (ቅኝት) — pentatonic modal systems
Tunings are approximated in 12-TET here. In practice, intervals bend, and they vary
by region and performer.
- **Tizita major** (C D E G A): nostalgic and longing. "Tizita" means memory or longing.
  It shares its pitches with the Western major pentatonic, so the phrasing and emotional
  context separate the two.
- **Tizita minor** (C D Eb G Ab): a darker, more mournful tizita.
- **Bati major** (C E F G B): bright, with a strong major third and leading tone. Named
  after the town of Bati in Wollo.
- **Bati minor** (C Eb F G Bb): sounds like the minor pentatonic, and is common in
  modern Ethio-jazz and pop.
- **Ambassel** (C Db F G Ab): the flat second gives it a distinctive, serious, almost
  "Phrygian" colour. Named after the Ambassel region of Wollo.
- **Anchihoye** (C Db F Gb A): the most unusual qenet, with a flat second, a flat fifth
  and a major sixth, which gives it a tense, haunting sound.
Instruments: krar (plucked lyre), masinko (single-string bowed fiddle), washint
(bamboo flute), begena (large lyre, often meditative/religious), kebero (hand drum).
Ethio-jazz (Mulatu Astatke, the Éthiopiques era) blends qenet with jazz harmony.
Hip-hop producers who sample this music often preserve the qenet and avoid
"correcting" the melody toward a Western key.

### Rhythmic character
- Much Ethiopian popular and folk music moves in a compound 6/8 or 12/8 feel. The
  "chik-chika" feel associated with eskista dance has a driving, shoulder-bouncing
  triplet pulse. Put a 12/8 feel under a 4/4 beat with triplet subdivision
  (drum style `ethio_6_8`, 12 steps per bar).
- West African musics are often built on a 12/8 timeline bell pattern with
  interlocking parts. Afrobeat sits in 4/4 with syncopated kick/hat interplay.
- Boom-bap (roughly 85–95 BPM), lo-fi (70–90, swung), trap (130–150, written half-time),
  house (120–128, four-on-the-floor).

### Other modal worlds (brief)
Arabic maqam and Turkish makam use microtones that 12-TET only approximates.
Indian raga is defined by melodic movement and ornaments as well as by its pitch set.
When a user references one of these, acknowledge the approximation.
"""


def midi_to_name(midi: int) -> str:
    return f"{NOTE_NAMES[midi % 12]}{midi // 12 - 1}"


def name_to_midi(name: str) -> int:
    name = name.strip()
    aliases = {"Db": "C#", "D#": "Eb", "Gb": "F#", "G#": "Ab", "A#": "Bb", "Cb": "B", "Fb": "E", "E#": "F", "B#": "C"}
    i = 2 if len(name) > 1 and name[1] in "#b" else 1
    pitch, octave = name[:i], int(name[i:])
    pitch = aliases.get(pitch, pitch)
    return NOTE_NAMES.index(pitch) + (octave + 1) * 12


def pitch_class(tonic: str) -> int:
    tonic = tonic.strip()
    aliases = {"Db": "C#", "D#": "Eb", "Gb": "F#", "G#": "Ab", "A#": "Bb"}
    return NOTE_NAMES.index(aliases.get(tonic, tonic))


def snap_to_scale(midi: int, tonic: str, scale: str) -> int:
    pcs = {(pitch_class(tonic) + s) % 12 for s in SCALES[scale]}
    for delta in (0, -1, 1, -2, 2):
        if (midi + delta) % 12 in pcs:
            return midi + delta
    return midi
