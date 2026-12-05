// 이터널 리턴 디스코드 서버 이모티콘 설문조사 설정
// 수정 후 브라우저를 새로고침하면 즉시 반영됩니다.

window.SURVEY_CONFIG = {
  title: "이터널 리턴 디스코드 이모티콘 설문조사",
  description:
    "서버에 등록할 이모티콘을 골라주세요! (정적 최대 100개 · 동적 최대 100개 선택 가능) 클릭해서 고른 뒤 하단의 [설문 제출하기] 버튼을 눌러주세요.",

  // 기본 그룹 보기: "category" | "macro" | "type" | "grade" | "none"
  defaultGroup: "category",

  // 기본 정렬 기준: "newest" | "oldest" | "anim_first" | "category" | "grade_desc" | "id_asc"
  defaultSort: "newest",

  // 선택 개수 제한 (0이면 무제한) — 디스코드 서버 부스트 기준 (정적 100 + 동적 100)
  limits: {
    minTotal: 1,
    maxTotal: 200,
    maxStatic: 100,
    maxAnimated: 100
  },

  // 응답자 추가 입력 필드 표시 여부
  askNickname: true,
  requireNickname: false,
  nicknameLabel: "닉네임 / 디스코드 ID (선택)",
  nicknamePlaceholder: "예: 실험체#1234",

  askComment: true,
  commentLabel: "추가 의견 (선택)",
  commentPlaceholder: "추가로 원하시는 이모티콘이나 의견이 있다면 남겨주세요."
};
