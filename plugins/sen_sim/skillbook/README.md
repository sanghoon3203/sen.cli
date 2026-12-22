# sen-baqool-pro (BAQOOL 실무 스킬북 플러그인)

`sen.cli`의 `sen_sim` 플러그인을 위한 통합 실무 스킬북 번들입니다.  
실무 피드백과 검증 과정을 거쳐 확립된 **블록즈케(`ブロック付け`) · 기초 구획 · 연성 열/환기 물리 규칙 · 설비 배치/범례 규격 · 굵은 볼드선 PDF 렌더링 · QA 게이트**를 단일 모듈형 플러그인으로 보존합니다.

## 구성

```text
sen-baqool-pro/
├── plugin.json
├── README.md
└── skills/
    └── baqool-pro/
        ├── SKILL.md
        └── references/
            ├── block_zuke_and_crawlspace.md
            ├── physics_and_envelope.md
            └── plot_drafting_and_qa.md
```

- **[SKILL.md](skills/baqool-pro/SKILL.md)**: 마스터 플레이북(원본 보호, CLI 표준 워크플로우, 필수 게이트 요약 및 레퍼런스 색인).
- **[block_zuke_and_crawlspace.md](skills/baqool-pro/references/block_zuke_and_crawlspace.md)**: 기초(`①給気室`·`②熱源室`·`③..k床下`), 1F/2F 폴리곤 직렬화, 대형 `LDK` 자동 세분화 및 4-strip `開放境界`, `玄関・ホール` 서브폴리곤, 볼드 테두리 렌더링 규칙.
- **[physics_and_envelope.md](skills/baqool-pro/references/physics_and_envelope.md)**: 엄격 6종 입력 게이트, YKK 사ッシ DB, 엑셀 동치 연성 모델(풍도 외벽 열손실 노드 제거, 수평 3등분 서브존), `0.08㎡` 후카시벽/PS, 동계·하계 가혹조건 매트릭스.
- **[plot_drafting_and_qa.md](skills/baqool-pro/references/plot_drafting_and_qa.md)**: 4종 범례 프로파일(`baqool_standards.json`), 허용/금지 그릴·점검구·2F 배기/스노우덕트·`外気に接する床`, A3 `1:50` 실무 도면 규칙, `plotPlan.qa` 및 필수 PDF 시각 검수 체크리스트.

## 연동 및 동기화

- 정본(소스): `plugins/sen_sim/skillbook/`
- 워크스페이스 스킬: `.agents/skills/baqool-pro/`
- 전역 Antigravity 플러그인: `~/.gemini/config/plugins/sen-baqool-pro/`
- 수치/범례 정본 데이터: `plugins/sen_sim/data/baqool_standards.json`

> 모든 문서에는 고객명·주소·특정 현장 좌표 등 PII를 포함하지 않습니다.
