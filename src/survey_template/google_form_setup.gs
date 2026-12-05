/**
 * Eternal Return 이모티콘 설문조사 — Google Form & 집계 시트 자동 생성 스크립트
 *
 * [사용 방법]
 * 1. https://script.google.com 접속 → [새 프로젝트] 생성
 * 2. 이 파일 전체를 붙여넣고 저장
 * 3. 상단 함수 선택에서 `createEmojiSurveyForm` 선택 → [실행] 클릭 (권한 승인)
 * 4. 하단 [실행 로그]에 출력된 `formUrl`과 `entries` 값을 `survey/config.js`에 붙여넣기
 * 5. 설문 응답이 모이면 `buildVoteRankingSheet` 함수를 실행해 득표 순위 시트를 자동 생성할 수 있습니다.
 */

// (선택) 배포한 설문 웹페이지 주소(끝에 / 포함). 입력하면 집계 시트에 이모티콘 미리보기 이미지(=IMAGE)가 표시됩니다.
const SURVEY_SITE_BASE_URL = ""; // 예: "https://your-site.pages.dev/"

// createEmojiSurveyForm 실행 후 출력된 스프레드시트 ID를 여기에 넣으면 buildVoteRankingSheet에서 자동 사용합니다.
const TARGET_SPREADSHEET_ID = "";

function createEmojiSurveyForm() {
  const form = FormApp.create("이터널 리턴 이모티콘 선호도 설문조사");
  form.setDescription(
    "이모티콘 선택 웹페이지에서 고른 항목이 자동으로 입력됩니다.\n" +
      "입력된 이모티콘 ID 목록을 확인하신 뒤 [제출] 버튼을 눌러주세요."
  );

  // 1. 항목 생성
  const nickItem = form.addTextItem()
    .setTitle("닉네임 / 디스코드 ID")
    .setRequired(false);

  const staticItem = form.addParagraphTextItem()
    .setTitle("선택한 정적 이모티콘 ID")
    .setHelpText("웹 선택기에서 자동 입력됩니다. (쉼표로 구분)")
    .setRequired(false);

  const animItem = form.addParagraphTextItem()
    .setTitle("선택한 동적 이모티콘 ID")
    .setHelpText("웹 선택기에서 자동 입력됩니다. (쉼표로 구분)")
    .setRequired(false);

  const countItem = form.addTextItem()
    .setTitle("선택 개수 요약")
    .setRequired(false);

  const commentItem = form.addParagraphTextItem()
    .setTitle("추가 의견")
    .setRequired(false);

  // 2. 응답 스프레드시트 생성 및 연결
  const ss = SpreadsheetApp.create("이터널 리턴 이모티콘 설문 응답");
  form.setDestination(FormApp.DestinationType.SPREADSHEET, ss.getId());

  // 3. 각 항목의 정확한 entry ID 자동 추출
  function extractEntryId(item) {
    const resp = form.createResponse();
    resp.withItemResponse(item.createResponse("PROBE_VALUE"));
    const url = resp.toPrefilledUrl();
    const m = url.match(/(entry\.\d+)=PROBE_VALUE/);
    return m ? m[1] : "";
  }

  const entries = {
    nickname: extractEntryId(nickItem),
    staticIds: extractEntryId(staticItem),
    animatedIds: extractEntryId(animItem),
    totalCount: extractEntryId(countItem),
    comment: extractEntryId(commentItem),
  };

  const publishedUrl = form.getPublishedUrl();

  Logger.log("========================================================");
  Logger.log("Google Form 생성 완료!");
  Logger.log("편집 URL       : " + form.getEditUrl());
  Logger.log("응답 URL       : " + publishedUrl);
  Logger.log("스프레드시트 URL: " + ss.getUrl());
  Logger.log("스프레드시트 ID : " + ss.getId());
  Logger.log("========================================================");
  Logger.log("아래 내용을 survey/config.js 의 googleForm 부분에 붙여넣으세요:\n");
  Logger.log(
    JSON.stringify(
      {
        formUrl: publishedUrl,
        submitMode: "prefill",
        entries: entries,
      },
      null,
      2
    )
  );
  Logger.log("========================================================");
}

/**
 * 설문 응답 시트를 읽어 이모티콘별 득표 순위 시트("득표 집계")를 자동 생성/갱신합니다.
 */
function buildVoteRankingSheet() {
  const ss = TARGET_SPREADSHEET_ID
    ? SpreadsheetApp.openById(TARGET_SPREADSHEET_ID)
    : SpreadsheetApp.getActiveSpreadsheet();

  if (!ss) {
    throw new Error(
      "TARGET_SPREADSHEET_ID 상수에 응답 스프레드시트 ID를 입력한 뒤 다시 실행하세요."
    );
  }

  const sheets = ss.getSheets();
  const respSheet = sheets[0];
  const values = respSheet.getDataRange().getValues();
  if (values.length <= 1) {
    Logger.log("아직 접수된 설문 응답이 없습니다.");
    return;
  }

  const headers = values[0].map((h) => String(h).trim());
  const staticCol = headers.findIndex((h) => h.indexOf("정적") !== -1);
  const animCol = headers.findIndex((h) => h.indexOf("동적") !== -1);

  const counts = {}; // id -> { type, count }

  function addList(raw, typeLabel) {
    if (!raw) return;
    const seenInRow = {};
    String(raw)
      .split(/[\s,\n]+/)
      .map((s) => s.trim())
      .filter(Boolean)
      .forEach((id) => {
        if (seenInRow[id]) return;
        seenInRow[id] = true;
        if (!counts[id]) counts[id] = { type: typeLabel, count: 0 };
        counts[id].count += 1;
      });
  }

  for (let r = 1; r < values.length; r++) {
    if (staticCol >= 0) addList(values[r][staticCol], "정적");
    if (animCol >= 0) addList(values[r][animCol], "동적");
  }

  const ranked = Object.keys(counts)
    .map((id) => ({ id: id, type: counts[id].type, count: counts[id].count }))
    .sort((a, b) => b.count - a.count || a.id.localeCompare(b.id));

  let outSheet = ss.getSheetByName("득표 집계");
  if (!outSheet) {
    outSheet = ss.insertSheet("득표 집계");
  } else {
    outSheet.clear();
  }

  const baseUrl = SURVEY_SITE_BASE_URL
    ? SURVEY_SITE_BASE_URL.replace(/\/+$/, "") + "/"
    : "";

  const headerRow = baseUrl
    ? ["순위", "구분", "이모티콘 ID", "득표수", "미리보기"]
    : ["순위", "구분", "이모티콘 ID", "득표수"];

  const rows = [headerRow];
  ranked.forEach((item, idx) => {
    if (baseUrl) {
      const imgPath =
        item.type === "정적"
          ? baseUrl + "assets/static/" + item.id + ".png"
          : baseUrl + "assets/animated/" + item.id + ".webp";
      rows.push([idx + 1, item.type, item.id, item.count, '=IMAGE("' + imgPath + '")']);
    } else {
      rows.push([idx + 1, item.type, item.id, item.count]);
    }
  });

  outSheet.getRange(1, 1, rows.length, headerRow.length).setValues(rows);
  outSheet.setFrozenRows(1);
  if (baseUrl && rows.length > 1) {
    outSheet.setRowHeights(2, rows.length - 1, 64);
    outSheet.setColumnWidth(5, 72);
  }
  Logger.log("득표 집계 완료! 총 응답 " + (values.length - 1) + "건, 득표 이모티콘 " + ranked.length + "종");
}
