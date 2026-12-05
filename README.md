# Eternal Return In-Game Emoji Extractor

이터널 리턴(Eternal Return) Steam 클라이언트에서 **정적 이모티콘(PNG)** 과 **동적 이모티콘(GIF + PNG)** 을 원클릭으로 추출하는 도구입니다.

- **패치 대응 (자동 탐색)**: 번들 해시를 하드코딩하지 않고 `StreamingAssets/aa/Addressables`에서 Emotion 프리팹 번들, `Emotion.spriteatlasv2` 및 모든 외부 CAB 의존성 번들을 자동 탐지합니다.
- **정적 이모지 (Static)**: `Emotion.spriteatlasv2`에서 원본 `m_Rect` + `textureRectOffset`을 복원해 정중앙 정렬된 투명 RGBA `PNG`로 추출합니다.
- **동적 이모지 (Animated)**:
  - **Spine 4.2 (`SkeletonGraphic`)**: 공식 `@esotericsoftware/spine-webgl` 4.2 런타임 + 로컬 Edge/Chrome 헤드리스 WebGL로 `RectMask2D` 클리핑 및 PMA 블렌딩을 포함해 원본 그대로 렌더링합니다.
  - **Unity UI (`Animator` / `AnimationClip`)**: `StreamedClip` / `DenseClip` / `ConstantClip` / `PPtrCurve` 커브를 평가하고 `RectTransform`, `Mask`, `SoftMask`, `RectMask2D`, `FillAmount`, 컬러/알파 트윈을 Canvas2D로 렌더링합니다.
  - 렌더링된 프레임은 투명 배경(`disposal=2`, 알파 임계값 적용)의 후가공 친화적 **GIF**로 인코딩하며, 각 동적 이모지의 대표 정적 **PNG**도 함께 저장합니다.

---

## 요구 사항

- **Windows 10 / 11** + Steam 이터널 리턴 클라이언트 설치됨
- **Python 3.10+** (`python`)
- **Node.js 18+** (`node`, `npm`)
- **Microsoft Edge** 또는 **Google Chrome** (헤드리스 WebGL/Canvas2D 렌더링에 사용, 별도 브라우저 다운로드 없음)

---

## 원클릭 실행 (패치 후 업데이트)

```bat
run.bat
```

탐색기에서 `run.bat`을 더블 클릭하거나 터미널에서 실행하면:
1. `.venv` 및 `renderer/node_modules`가 없으면 자동 설치합니다.
2. 설치된 이터널 리턴 클라이언트 버전(`version`, `buildNum`, `rev`, `catalog.hash`)을 확인합니다.
3. 이전 추출 이후 패치가 있었으면 변경된 번들을 자동 탐지해 전체 추출을 수행합니다. (동일 버전이면 자동 스킵, 강제 재실행은 `run.bat --force`)

---

## 출력 폴더 구조 (`output/`)

```text
output/
├── manifest.json             # 클라이언트 버전 및 전체 이모지 메타데이터 인덱스
├── static/                   # 정적 이모티콘 PNG (예: Emotion_Common_*.png)
├── animated/
│   ├── gif/                  # 동적 이모티콘 투명 GIF (Spine 4.2 + Unity Animator)
│   ├── png/                  # 동적 이모티콘 대표 정적 PNG (공식 썸네일 우선)
│   └── frames/               # (--keep-frames 옵션 시) 프레임별 RGBA PNG 시퀀스
└── extra_atlas/              # 프리팹에 연결되지 않은 추가 단독 스프라이트 PNG
```

---

## 설정 및 CLI 옵션

기본값은 `config.json`에서 수정할 수 있습니다.

```json
{
  "game_dir": "",
  "output_dir": "output",
  "fps": 25,
  "animated_size": 256,
  "extract_extra_atlas": true,
  "keep_frames": false,
  "alpha_threshold": 96
}
```

| 옵션 | 설명 |
| --- | --- |
| `--game-dir <경로>` | 이터널 리턴 설치 폴더 수동 지정 (미지정 시 Steam 레지스트리/라이브러리 자동 탐색) |
| `--output <경로>` | 출력 폴더 변경 (기본 `output`) |
| `--fps <정수>` | 동적 GIF 초당 프레임 수 (기본 `25` = 프레임당 정확히 40ms) |
| `--size <정수>` | 동적 GIF 캔버스 크기 px (기본 `256`) |
| `--alpha-threshold <0~255>` | GIF 투명/불투명 경계 알파 임계값 (기본 `96`) |
| `--only <all\|static\|animated\|spine\|unity>` | 특정 종류만 선택 추출 |
| `--filter <문자열>` | 프리팹 이름 부분 일치 필터 (테스트/개별 추출용) |
| `--keep-frames` | 동적 이모지의 개별 RGBA PNG 프레임 시퀀스도 함께 저장 |
| `--force` | 클라이언트 버전이 같아도 강제 재추출 |
| `--rescan` | 번들 캐시(`.cache/bundle_index.json`) 무시하고 Addressables 재스캔 |

### 실행 예시

```bat
:: 강제 전체 재추출
run.bat --force

:: 동적 이모지만 30fps, 512px, 개별 PNG 프레임까지 저장
run.bat --only animated --fps 30 --size 512 --keep-frames --force

:: 특정 캐릭터 이모지만 테스트 추출
run.bat --filter Abigail --force
```

---

## 자체 호스팅 이모티콘 설문조사 (외부 공유 링크 + 로컬 SQLite DB)

Google Form 없이 내 PC에서 바로 설문 서버를 열고, 이미 설치된 `cloudflared`를 통해 **외부 공유용 HTTPS 링크**를 발급받아 실시간으로 응답을 **로컬 SQLite DB(`data/survey.db`)** 에 집계합니다.

### 원클릭 실행
```bat
:: 1. 설문 웹페이지 빌드/갱신 (최초 1회 또는 게임 패치 후)
build_survey.bat

:: 2. 외부 공유 링크 발급 + 로컬 SQLite DB 집계 서버 실행 (추천)
start_survey.bat

:: 3. 외부 공개 없이 내 PC에서 집계 결과 확인/내보내기만 할 때
admin_dashboard.bat
```

### 주요 기능
- **외부 공유 링크 자동 발급**: `start_survey.bat` 실행 시 `https://xxxx.trycloudflare.com` 링크가 생성되어 클립보드에 자동 복사됩니다. (포트포워딩·계정 불필요, 창이 열려 있는 동안 접속 유지)
- **로컬 SQLite DB (`data/survey.db`)**: WAL 모드, 브라우저별 `voter_token`으로 중복 제출 방지 및 본인 선택 수정 지원, IP 해시 기반 과도한 요청 제한(Rate Limit) 적용
- **내 PC 전용 관리자 대시보드 (`http://127.0.0.1:8080/admin`)**:
  - 외부 터널(`Cf-Ray`/`X-Forwarded-For` 등) 경유 접근을 403으로 자동 차단
  - 5초 실시간 자동 새로고침, 이모티콘 이미지 포함 실시간 득표 순위표, 개별 응답 로그/삭제
  - **원클릭 내보내기**: 득표 순위 CSV(Excel 호환), 개별 응답 CSV, 전체 DB JSON 백업, **상위 N개 원본 고화질 PNG/GIF 일괄 ZIP 다운로드**
- **설문 규칙 수정**: [survey/config.js](survey/config.js)에서 제목, 설명, 최소/최대 선택 개수(`maxTotal`, `maxStatic`, `maxAnimated`), 닉네임·의견 입력 여부 자유롭게 변경 가능


