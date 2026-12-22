# Physics, Envelope, and Harsh-Condition Verification Rules

This chapter consolidates the engineering parity and simulation guardrails implemented across `plugins/sen_sim/uvalue.py`, `plugins/sen_sim/physics.py`, `plugins/sen_sim/baqool_solver.py`, `plugins/sen_sim/model_builder.py`, and `plugins/sen_sim/manifest.py`.

## 1. Strict 6-Input Manifest & Envelope Rules

Do not finalize a simulation when critical inputs are missing. The strict gate checks:
1. Plan views (`1F`, and `2F` for 2-story houses) with complete room/wall geometry.
2. Elevation / section heights (`FL`, `CH`, sill height, exhaust tower height).
3. Foundation specification (`布基礎` vs `ベタ基礎`, footing wall insulation, `基礎A/B` 10% guard).
4. Insulation specs (exterior wall, roof/ceiling, lower roof `下屋`, overhang floor `外気に接する床`).
5. Window / sash schedule with confirmed individual `U`-values (`MissingWindowUError` if unknown — never substitute an average `U`-value silently).
6. Location / climatic region (`city`, winter design outdoor temp, summer design outdoor temp).

- If any mandatory item is unconfirmed, `inputGate.status` returns `INPUT_INCOMPLETE` and blocks final `SIM結果.pdf` emission unless `"preview": true` is explicitly requested for draft inspection.
- **Sash decoding**: decode YKK APW / triple / double sash tokens accurately and reject non-window niches or off-paper legend tables.
- **Foundation & overhang separation**: track `下屋` (lower roof), `上屋` (upper roof), and `外気床` (`overhangFloor`) separately so `totalHeatLossWK` reconciles cleanly between `uvalue.py` and `BuildingModel`.

## 2. Coupled Thermal & Airflow Solver Decisions

### Original Excel Parity
- Keep the steady-state coupled buoyancy/pressure airflow + nodal heat-balance network faithful to the original BAQOOL Excel equations (`baqool_solver.py`).
- **Removed exterior chase heat-loss node**: do **not** add a separate heat-loss node for exterior-wall vertical chases (`ふかし壁`), because the exterior wall UA already accounts for that envelope path (avoiding double-counting).

### Horizontal 3-Equal-Area (`A/3`) Room Subzones
- Divide each room **horizontally** into 3 equal-area (`A/3`) plan bands (`西/中央/東` or `南/中央/北`) with adjacent mixing (`0↔1↔2`).
- Report the arithmetic mean `(T0 + T1 + T2) / 3` as the macro room temperature and the minimum band temperature for comfort/perimeter checks.
- Do **not** split subzones into thin window slivers or upper/lower vertical strata (`verticalDeltaTC = 0.0`).
- Maintain exact energy conservation invariant (`conservationResidualW == 0.0`, within `1e-5 W`).

### Vertical Chases (`ふかし壁` / `PS`)
- Require **net interior free area `>= 0.08 m²`** after deducting `45 mm` framing studs and any pipes inside the chase.
- Standard depths:
  - Interior `軸組`: `D105` (minimum `D60` when verified `>= 0.08 m²` net area).
  - Exterior wall `ふかし壁`: **`D120`** recommended to preserve `>= 60 mm` clear throat past `t=50` interior insulation (PPTX Slide 74).
  - `2×4` framing: `89 mm` standard cavity.
- Triangular `PS` dual-use is acceptable when labeled with the exact `pipeSpaceNote` from `baqool_standards.json`.
- Hidden-zone preference order: `cupboard` → `ps` → `closet` → `exposed`.

### Winter Heating vs Summer Cooling Rules
- **Underfloor heating (`床下AC` / `床下放熱器`)**:
  - Cold-region Mitsubishi baseline: `>= 6.0 kW`, wired remote, fully concealed underfloor.
  - Default design run checks `heatSourceTempC = 26.0℃`; if habitable rooms fall below `23.0℃`, emit `heatSourceGuidance` with required heat-source temperature (`solve_required_heat_source_temp`).
- **Underfloor cooling / dry mode is strictly prohibited** (condensation guard: returns `totalLoadW = 0.0` when `coolingZone == "underfloor"`).
- **Summer cooling**:
  - `2F` main wall-mounted AC (`>= 2.8 kW` Hokkaido/Tohoku, `>= 4.0 kW` elsewhere).
  - Recommend/apply `1F` auxiliary cooling AC (`>= 2.0 kW`) with thermostat clamping toward `coolingSetpointC` (`26.0℃`) for hall-stair LDKs, LDK `>= 25 m²`, or floor area `>= 132 m²` (`40坪`).

## 3. Designer Review Gate & Harsh-Condition Matrix

### Review Gate (`_evaluate_review_gate`)
- Trigger `requiresDesignerReview = true` whenever any habitable room is `< 20.0℃` (winter), habitable spread `> 3.5℃`, or summer habitable max `> 27.0℃`.

### Mandatory Stress Matrix on Real Projects
1. **Baseline design winter** (`heatSourceTempC: 26.0`): record min/max/spread and `heatSourceGuidance`.
2. **Recommended winter heat-source temperature**: verify habitable rooms reach `>= 23.0℃` (and check non-habitable comfort).
3. **Extreme cold + filter clog**: `-15.0℃` (or harsh regional temp) with `grilleFilter: true` (`×0.47` resistance), verifying finite numbers, zero NaN, and `conservationResidualW == 0.0`.
4. **Peak summer (`+35.0℃`)**: compare `2F`-only cooling vs `2F + 1F補助 (auxCooling1FW: 2000)`, confirming `LDK` drops toward setpoint and underfloor cooling stays blocked.
