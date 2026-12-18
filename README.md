# `sen.cli` — 무손실 JWW/JWC 건축 도면 이해 · 자동 작도 · 플러그인 루프 CLI

`sen`은 일본 목조주택 CAD 포맷(`.jww` / `.jwc`)을 외부 Windows DLL이나 Excel 매크로에 의존하지 않고 **순수 Rust 단일 바이너리로 무손실 파싱·이해하고**, 그 위에서 **① 추가 도면 생성(`companion`), ② 시뮬레이션 결과 기반 자동 도면 작도 루핑(`loop`), ③ 외부 어플리케이션 플러그인을 통한 계산·결과 도출**을 수행하는 크로스플랫폼 CLI 및 MCP 서버입니다.

---

## 1. 아키텍처 (5개 크레이트 + `sen` CLI/MCP)

| 크레이트 / 바이너리 | 역할 |
|---|---|
| `crates/sen-core` | 크로스플랫폼 안전 파일 I/O(원본 덮어쓰기 차단), 에러, 결정론적 JSON/Math, 레이어 역할 매핑 |
| `crates/sen-codec` | MFC `CArchive` 기반 `.jww` 무손실 디코더/인코더, MS-DOS `.jwc` (`jw_cad(c)data`: `2421B f32` / `2389B u16` 양 프로필) 레코드 단위 무손실 코덱 및 `.jwc ↔ .jww` 양방향 브리지 |
| `crates/sen-understand` | 뷰 분리, 레이어 역할 추론, 일본 목조주택 `通り芯(910/1000 모듈 그리드)` 추론, **L3 다층 2.5D/3D 건물 조립(`吹抜`·`下屋`·`上下階壁直下率`)**, SVG 증거 렌더러, 공간 질의 8종 및 통합 `Building IR (sen-building-ir/1)` |
| `crates/sen-engine` | L1/L2 검증 트랜잭션 엔진, Patch v2/Jw 명령/단열 해치/리컬러 실행기, 추가 도면(`companion`: `clone` / `blank --extract-base`) 생성기 |
| `crates/sen-plugin` | JSON-over-stdio 외부 플러그인 프로토콜(`sen-plugin-request/1` ↔ `sen-plugin-response/1`) 및 다회차 자동 작도 루프 오케스트레이터 |
| `bins/sen` | `sen` 단일 바이너리 CLI (`inspect`, `understand`, `query`, `draft`, `companion`, `loop`, `mcp`) |

---

## 2. 빠른 시작

### 빌드 및 테스트
```bash
cargo test --workspace
cargo build --release
```

### 주요 CLI 명령어

1. **도면 무손실 검사 (`.jww` / `.jwc`)**
   ```bash
   sen inspect drawing.jww
   sen inspect legacy.jwc
   ```
2. **도면 이해 & 통합 `Building IR` / 시각 증거 SVG 생성**
   ```bash
   sen understand drawing.jww --ir building_ir.json --svg view.svg
   sen understand legacy.jwc --ir legacy_ir.json --svg legacy.svg
   ```
3. **AI 에이전트용 공간 질의**
   ```bash
   sen query summary drawing.jww
   sen query find_text drawing.jww --data '{"query":"거실"}'
   sen query measure drawing.jww --data '{"idA":"e0","idB":"e1"}'
   ```
4. **해당 도면 기반 추가 도면(`companion`) 생성**
   ```bash
   # 기존 도면을 무손실 복제해 제목/주석을 추가한 도면 생성
   sen companion drawing.jww --out plot_copy.jww --mode clone --title "換気プロット図"

   # 백지 JWW에 인식된 방 경계·실명·通り芯 버블까지 자동 작도한 신규 도면 생성
   sen companion drawing.jww --out zone_sheet.jww --mode blank --extract-base --title "BLOCK PLAN"

   # 1층·2층(단일 시트 또는 복수 파일)을 정합해 벽 직하율 체크 도면 생성
   sen companion 1f.jww --extra 2f.jwc --out overlay_check.jww --mode overlay
   ```
5. **플러그인 기반 시뮬레이션 ↔ 자동 작도 루핑 (`loop`)**
   ```bash
   # U값 계산 플러그인 실행
   sen loop drawing.jww --plugin "python3 plugins/examples/uvalue_plugin.py" --out out_u.jww --report u_report.json

   # 2회차 시뮬레이션 결과 작도 루프 + 추가 도면(sim_overlay.jww) 동시 발행
   sen loop drawing.jww --plugin "python3 plugins/examples/sim_loop_plugin.py" --out out_sim.jww --companion-dir companions --report sim_report.json --max-iter 5

   # [실전 2단 플러그인] 1단계: UA/ηAC + 난방/냉방 + 2.5D 床ガラリ 추천안(A/B/C) + PDF 자동 생성
   sen loop 1f.jww --extra 2f.jwc --plugin "python3 plugins/sen_sim/cli_plugin.py" --companion-dir out_rec --params '{"city":"札幌","mode":"both","pdfOut":"out_rec/report.pdf"}'

   # [실전 2단 플러그인] 2단계: 선택한 추천안(예: A) 확정 작도 → 재해석 검증 → 최종 .jww + .pdf 발행
   sen loop 1f.jww --extra 2f.jwc --plugin "python3 plugins/sen_sim/cli_plugin.py" --out house_sim.jww --companion-dir out_final --params '{"city":"札幌","mode":"both","applyOption":"A","pdfOut":"out_final/final.pdf"}'
   ```
6. **순수 Rust MCP 서버 구동**
   ```bash
   sen mcp
   ```

---

## 3. 문서 안내
- 아키텍처 상세: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- 외부 플러그인 프로토콜: [docs/PLUGIN_PROTOCOL.md](docs/PLUGIN_PROTOCOL.md)
