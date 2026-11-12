# Tyre compound selection audit

Phase 5 does more than BOX or STAY_OUT. `brief_strategy` publishes:

- `recommended_compound`: the actual compound name on the first stop of the chosen plan, such as `C3`
- `recommended_tyre`: the visual name when the pit context has one (`softs`, `mediums`, `hards`, `inters`, `wets`)

The visual name is the one the driver hears. A C-code is not translated into "mediums", because the visual label depends on the weekend and is not implied by the actual compound.

`PacketTyreSetsData` (packet 12) is decoded for the player car only. Each set has actual compound, visual compound, wear, available, and fitted. There is no field for the tyre the driver has highlighted in the MFD for the next stop. The fitted flag is the tyre on the car now, not the pending selection.

The radio library has no clip that says "mediums" or "check the MFD". The urgent box clip remains `PIT_002` ("Box this lap. Box, box."). The compound sentence is appended to the published text and to talkback answers. If the clip plays, the extra sentence is on the card and in the text fallback. It is not a second generated clip, and the box call does not wait for ElevenLabs.
