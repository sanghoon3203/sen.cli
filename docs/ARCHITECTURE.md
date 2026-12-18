# `sen.cli` 아키텍처 설계

## 1. 핵심 원칙: Dual-Track Lossless Architecture

건축 CAD(특히 Jw_cad `.jww` / `.jwc`)는 단순 기하 좌표 집합이 아니라 헤더 설정, 레이어/그룹 축척, 블록 정의, 펜 테이블, 특수 제어 문자가 결합된 바이너리 문서입니다. 이를 단순 평면 좌표로 변환했다가 다시 저장하면 원본 구조가 손실됩니다.

따라서 `sen.cli`는 읽기와 쓰기를 **이원화(Dual-Track)** 합니다:
1. **쓰기/편집 트랙 (`sen-codec` + `sen-engine`)**: `.jww`는 MFC `CArchive` 헤더·미수정 `Span`을 보존하고, MS-DOS `.jwc` (`jw_cad(c)data`: `fixed2421_f32` / `fixed2389_u16`)는 고정 헤더 미수정 슬롯·CP932 문자열 풀·DOS far-pointer를 원형 유지합니다. 변경·추가 엔티티는 L1(스키마) + L2(독립 플래너 교차 검증) + 재디코드를 거쳐 패치하며, 원본 덮어쓰기는 `fsx::write_new(create_new)`로 원천 차단됩니다.
2. **이해/질의 트랙 (`sen-understand`)**: 코덱이 디코딩한 문서를 모델 밀리미터(`model-mm`) 좌표계로 투영해 뷰 분리, 레이어 역할, 벽/방/개구부/그리드/단면 레벨, 그리고 플러그인·AI 에이전트 공용 **`Building IR (sen-building-ir/1)`** 을 생성합니다.

---

## 2. 3대 핵심 워크플로우

### A. `通り芯` 모듈 추론 및 L3 다층 건물 조립 (`sen-understand::grid` & `assembly`)
- **모듈 그리드(`grid.rs`)**: `910mm(尺)` · `1000mm(メーター)` · `955mm(京間)` · `900mm` 모듈과 `壁芯`/`外面` 기준을 추론해 가상/명시 `通り芯(X1.., Y1..)` 축과 벽체 모듈 스냅을 산출합니다.
- **L3 2.5D/3D 건물 조립(`assembly.rs`)**: 단일 다중 뷰 시트 또는 `--extra` 복수 파일(`.jww`/`.jwc` 혼용 가능)에서 `1F`/`2F`/`3F`/`断面図`를 공용 건물 좌표계로 정합하고, `吹抜`·`階段`·바닥-천장 연결(`verticalLinks`), 외피 분해(`下屋屋根`·`オーバーハング床`·방위별 외벽/개구부), 일본 목조주택 `上下階壁直下率(structuralCheck)`를 산출합니다.

### B. 추가 도면 작성 (`sen-engine::companion`)
- **`overlay` 모드**: L3 다층 정합 결과로 1층 벽(`0:1`), 2층 직하 벽(`0:3`), 비직하 2층 벽(`0:4` 점선 강조), `通り芯` 버블(`0:0`), 직하율 요약을 자동 작도합니다.
- **`clone` 모드**: 원본 `.jww`의 헤더·블록·기하를 보존한 사본 위에 제목 변경, 주석 추가, 신규 레이어 작도를 수행합니다.
- **`blank` 모드 (`--extract-base`)**: `sen_codec::builder::blank_jww`로 원본의 주 축척을 승계한 깨끗한 `.jww`를 생성하고, `sen-understand`가 추출한 방 폴리곤(`0:1`), 실명(`0:2`), 그리드(`0:0`)를 자동 작도해 **블록즈케·설비 배치용 바탕 도면**을 즉시 만들어냅니다.

### C. 시뮬레이션 결과 기반 자동 작도 루핑 (`sen-plugin::run_loop`)
1. 현재 작업 중인 `.jww` 바이트에서 `sen-building-ir/1` 생성
2. 외부 플러그인 프로세스에 JSON 요청(`sen-plugin-request/1`) 전달
3. 플러그인이 계산 결과(`results`)와 도면 수정 명령(`draftOps`) 반환
4. `sen-engine`이 `draftOps`를 L1/L2 검증 후 도면에 반영(`working_bytes` 갱신)
5. `converged: false`이면 갱신된 도면에서 다시 `Building IR`을 뽑아 다음 회차 반복, `converged: true`이면 최종 `.jww`·추가 도면(`companionSheets`)·결과 리포트 JSON 확정

### D. 실전 물리·외피·PDF 플러그인 (`plugins/sen_sim/`)
- **`uvalue.py`**: JIS 45종 단열재 `λ`·목조 열교비(`在来 83/17`, `2×4 77/23`)·창호 코드 디코딩 기반 `UA`, `ηAC`, 지역별 `断熱等級(4~7)` 산출.
- **`physics.py`**: 다층 부력·압력(Newton-Raphson) ↔ 열평형 연성 해법(동계 난방 + 하계 일사/SHF 클램프/바닥하 결로 가드) + 실별 **2.5D Sub-Zone(`Perimeter` / `Core-Lower` / `Core-Upper`)** 분할로 `床ガラリ` 좌표에 따른 쇼트서킷·콜드드래프트 변화를 계산.
- **`recommender.py` & `pdf_report.py`**: 1단계 비파괴 추천안(`A/B/C`) 비교 시트 및 2페이지 A3 PDF 자동 생성 → 2단계 설계자 선택안(`applyOption`) 확정 작도 루프 수행.

### E. AI 에이전트 연동 (`sen mcp` & `sen query`)
- Node.js나 외부 호스트 브리지 없이 순수 Rust stdio JSON-RPC 2.0 MCP 서버(`sen mcp`)로 `sen_inspect`, `sen_understand`, `sen_query`, `sen_draft`, `sen_companion`, `sen_loop`를 직접 제공합니다.
