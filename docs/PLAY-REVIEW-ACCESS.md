# 심사 접근 보완 — 2026-11-27

## 구현 및 검증

- MY 하단 `보상 기능 테스트 체험 / Review demo`에서 동일한 고객 MY 템플릿의 샘플 모드에 접근한다.
- 웹 `/review-demo`, 모바일 번들 `/review-demo.html`. 번들 생성 시 일반 MY와 같은 rewards.html에서 생성한다.
- 계정·저장값·영수증 사진·후기·지급 기록은 페이지 메모리에서만 유지한다. 새로고침하면 지워진다.
- 실제 인증기관 호출, 실제 적립·지급·관리자·삭제 API는 호출하지 않는다. 샘플 토큰은 운영 API에서 401로 거부된다.
- 샘플 인증, 선정, 영수증 채우기, 접수, 승인, 반려, 지급 신청, 처리 중, 지급 완료 상태를 확인할 수 있다. 지급 폼은 수정 불가능한 샘플 수취정보를 사용한다.
- 실제 본인인증 흐름을 대체하거나 실제 서버 검증을 통과한 것으로 표시하는 기능이 아니다. 체험 안내를 항상 상단에 표시하고 일반 사용자도 같은 경로로 접근한다.
- 브라우저에서 샘플 접수 → 검토 중 300P → 승인 → 지급 신청 300P 예약 → 처리 중 → 지급 완료 300원, 두 번째 영수증 반려 및 미적립을 확인했다.
- Node 격리 검사, 임시 서버 API 접근 거부 검사, 기존 모바일 검사 통과.

## Play에 넣을 영문 안내 초안

Name: Guest recommendations and isolated reward demo

Username/password: 비워 둔다. 실제 로그인이 아니므로 회사명·문의메일을 사용자명으로 기재하지 않는다.

Other instructions (500자 이내):

Use the app without signing in. Choose a location manually if GPS is unavailable, then a menu and restaurant. Open MY and tap "Review demo" at the bottom. No credentials are needed. Use the English-labelled sample controls to verify, enroll, fill a sample receipt, submit, approve/reject, and simulate payout states. This uses the same customer screens with memory-only sample data. Real phone verification and cash payouts remain restricted; no real personal or bank data is required in the demo.

## 반영 전 남은 단계

1. 웹 서버와 정적 파일을 운영 배포하고 `/review-demo`의 격리 및 동작을 재확인한다.
2. 최신 모바일 번들을 새 버전 코드로 재빌드하고 서명·설치·실기기 복귀와 업로드를 확인한다. 기존 Play AAB 1.0.2에는 이 기능이 없다.
3. 심사 안내를 실제 새 설치물과 대조해 저장한다. 현재 전체 기능 접근 확인을 무조건 다시 선언하지 않는다. Google의 실제 본인인증 기능 심사 요구를 충족하는지는 검토가 필요하며, 샘플 데모만으로 전체 기능 심사 접근이 확정되었다고 주장하지 않는다.
4. 개인정보 방침의 본인확인 항목과 Play 데이터 보안 선언을 실제 데이터 처리와 대조한다. 인증업체의 계약상 지위·약관·보유기간은 업체 문서를 추가 확인한다.

이 작업에서 운영 배포·콘솔 수정·재심사 제출·실제 지급은 하지 않았다.
