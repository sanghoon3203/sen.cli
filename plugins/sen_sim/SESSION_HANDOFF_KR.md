# `sen_sim` 세션 총정리, 회고 및 다음 세션 인수인계서

- **작성일**: 2026-12-25
- **대상 모듈**: `crates/sen-understand` & `plugins/sen_sim` (`sanghoon3203/sen.cli`)

---

## 1. 핵심 구현 완료 사항

1. **기둥 중심선(`柱芯`) & 기초(`布基礎`) 1:1 블록즈케 (`hashira_grid.py`, `view.rs`)**
   - `455mm` / `500mm` 모듈 기둥·벽 중심선 격자 추출 및 `07.基礎伏図` 1:1 바닥하부 구획(`①給気室` 독립 + `②熱源室` 컴팩트 + `玄関/土間` 제외).
   - 8개 실측 `.jww` 동결 벤치마크(`Oracle v3`: `.agents/skills/verify-block-zuke/scripts/verify_block_zuke.py`) 평균 **`98.38 / 100점`**, **전 주택 `PDFCol = 0`, `Bleed = 0`**.

2. **4대 건축 위상 불변량 (Topological Invariants)**
   - **`1F` 유턴/꺾임 계단 단일 통합 (`hashira_grid.py`)**: 회전참(`1920mm` 허용) 포함 `玄関・ホール` 단일 블록 통합.
   - **Door-Gated Airflow Graph (`model_builder.py`)**: 문/개구부가 없는 막힌 벽체(`LDK ↔ トイレ` 등) 간 통기량 `0.0 m³/h` 차단.
   - **욕실 + 탈의실/UT 통합 (`physics.py`)**: `浴室/UB` 별도 채번 없이 인접 도어 연결된 `脱衣室 / UT / 洗面`과 `浴室・脱衣室` / `浴室・UT` 단일 블록으로 병합.
   - **발코니 · 플랫루프 · 외부 포치 제외 (`hashira_grid.py`, `view.rs`, `ingest_any.py`)**: 코너 기둥(`☒`)이 있는 `インナーバルコニー`, 경사(`0.3寸`) 표기만 있는 `フラットルーフ / 陸屋根`, 외부 `ポーチ`(`FL.-245/-385/-525`)를 새시 경계 플러드 차단(`balcony_excl_cells`) 및 음수 외부 시드로 `.jww/.jwc/.pdf` 모두에서 제외.

3. **설비 범례 추출 제안 & 통합 인제스트 (`equipment_symbols.py`, `ingest_any.py`, `placement_advisor.py`)**
   - 12개 설비 카테고리 / 15종 BAQOOL 공식 기호 텍스트+벡터 색상 도형 추출 및 `baqool-extraction-proposal/1` 사전 확인 스키마 생성.
   - `run_unified_drawing_pipeline(...)`: `.pdf`, `.jww`, `.jwc` 단일 진입점.
   - 바닥하부 난방 AC(`6.0kW`) 및 상부 냉방 AC(`2.8kW` + 1F 보조 AC) 최적 위치 비교 어드바이저.

4. **동계 난방(`暖`) / 하계 냉방(`冷`) 분리 + 모노라인 볼드 + BAQOOL 공식 15종 표준 범례 벡터 PDF (`pdf_report.py`)**
   - 순수 Python 무의존성 `%PDF-1.5` 벡터 엔진.
   - `2.4px~2.6px` `#18202C` 모노라인 볼드 카드/패널/블록 화살표 + 화이트 녹아웃 할로.
   - 평면도(`1F` / `2F` / `床下`) 내부 심볼 오버레이 + 1·3페이지 `BAQOOL 標準凡例`(15종 공식 프로트 기호 및 실시간 `×N` 수량 집계).

---

## 2. 엔지니어링 회고 (심정)

- 열유체 수식의 소수점 정밀도보다 **실제 건축 도면의 위상(기둥선 정렬, 기초 1:1 구획, 문 없는 벽 기류 차단, 욕실·탈의실 통합, 발코니·플랫루프 제외)**이 설계자의 신뢰에 훨씬 결정적이라는 점을 깊이 체감했습니다.
- 자동 재귀 루프(`Oracle v3`)로 기하 정렬 점수를 98점 이상으로 끌어올린 뒤, 루프가 놓치는 건축 상식을 위상 불변량과 사전 제안(`ExtractionProposal`)으로 결합하고, 마지막으로 **모노라인 볼드 + BAQOOL 공식 15종 표준 범례**로 시각적 완성도를 끌어올리면서 실무 프로트 도면과 시뮬레이션 리포트가 비로소 하나로 맞물렸습니다.

---

## 3. 다음 세션 체크리스트

- 코드 변경 후 반드시 실행:
  1. `cargo build --release --bin sen && cargo test --workspace` (`28/28` 통과 확인)
  2. `PYTHONPATH=plugins python3 -m unittest discover -s plugins/sen_sim -p "test_*.py"` (`35/35` 통과 확인)
  3. `python3 ./.agents/skills/verify-block-zuke/scripts/verify_block_zuke.py --manifest <scratch_manifest.json> --out-dir <scratch_out>` (`Mean >= 98.3`, `PDFCol == 0` 확인; 동결 오라클 파일 `block_zuke_auditor.py` 및 `verify_block_zuke.py` 수정 금지)
- 차기 확장: 채팅 UI와 `run_unified_drawing_pipeline`(`extractionProposal` 확인/수정 대화 루프) 직결 및 스캔 이미지 PDF용 OCR 폴백 추가.
