# `sen.cli` 외부 플러그인 프로토콜 (`sen-plugin/1`)

`sen loop`는 도메인 로직(U값 계산, CONTAM/EnergyPlus 공조·환기 시뮬레이션, 자재 적산, 법규 검토 등)을 CLI 코어에 하드코딩하지 않고, **표준 입출력(`stdin` / `stdout`) JSON 프로토콜**을 통해 임의의 언어(Python, Node, Rust, Go 등)로 작성된 외부 플러그인을 실행합니다.

---

## 1. CLI → 플러그인 요청 (`stdin`: `sen-plugin-request/1`)

```json
{
  "schema": "sen-plugin-request/1",
  "iteration": 1,
  "maxIterations": 5,
  "sourceFile": "/abs/path/to/plan.jww",
  "workingHash": "sha256...",
  "building": {
    "schema": "sen-building-ir/1",
    "views": [ ... ],
    "texts": [ ... ],
    "summary": { "views": 1, "rooms": 4, "walls": 12, "roomAreaM2": 85.4 }
  },
  "params": {
    "u_wall": 0.25
  }
}
```

---

## 2. 플러그인 → CLI 응답 (`stdout`: `sen-plugin-response/1`)

```json
{
  "schema": "sen-plugin-response/1",
  "converged": false,
  "results": {
    "uaValueWM2K": 0.24,
    "heatingLoadKw": 2.45
  },
  "draftOps": [
    {
      "op": "add",
      "tempId": null,
      "entity": {
        "kind": "text",
        "layer": "0:2",
        "at": [1820.0, 910.0],
        "text": "[SIM] LDK: 21.8C",
        "height": 3.0,
        "width": 3.0,
        "spacing": 0,
        "angle": 0,
        "style": null,
        "color": 2
      }
    }
  ],
  "companionSheets": [
    {
      "name": "sim_overlay.jww",
      "mode": "blank",
      "extractBase": true,
      "title": "SIM RESULT",
      "ops": []
    }
  ],
  "diagnostics": [
    { "level": "info", "message": "Pass 1 completed" }
  ]
}
```

### 필드 규칙
- `converged` (`bool`, 기본 `true`): `false`면 `draftOps` 반영 후 다음 회차에서 갱신된 `building` IR로 플러그인을 재호출합니다.
- `results` (`any`): 도메인 계산 결과값. 최종 `sen-loop/1` 출력 및 `--report` JSON에 그대로 포함됩니다.
- `draftOps` (`array`, 선택): Patch v2 규격 연산 배열(`add`, `modify`, `delete`, `translate`, `setLayer`, `setPen`). 모든 연산은 `sen-engine`의 L1/L2 검증을 통과해야 반영됩니다.
- `companionSheets` (`array`, 선택): `--companion-dir`가 지정된 경우 최종 회차 완료 시 지정된 이름의 추가 `.jww` 파일을 자동 생성합니다.
