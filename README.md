# 매매 타이밍

국장·미장 종목의 매수·매도 4조건, 가격 안전장치(진입·손절·목표), 매크로 방어 프레임, 공포탐욕 지수, 4관점 스코어카드를 한 화면에서 보는 GitHub Pages 대시보드입니다.

## 구조

- `site/index.html` — 대시보드 페이지 (탭: 종합 · 차트 · 매크로·심리 · 스코어)
- `scripts/build_snapshot.py` — Yahoo Finance 공개 시세로 지표를 계산해 `site/data/snapshot.json`을 만듭니다 (표준 라이브러리만 사용)
- `watchlist.json` — 보여줄 종목 목록
- `.github/workflows/update.yml` — 장중 30분마다 스냅샷을 다시 만들고 Pages에 배포

## 종목 바꾸기

`watchlist.json`에 Yahoo Finance 티커로 추가하세요. 코스피는 `.KS`, 코스닥은 `.KQ`를 붙입니다.

```json
{"symbol": "225190.KQ", "name": "LK삼양", "market": "KR"}
```

커밋하면 Actions가 바로 다시 배포합니다.

## 처음 설정

저장소 Settings → Pages → Build and deployment → Source를 **GitHub Actions**로 두세요. 이후 Actions 탭에서 "시세 갱신 및 배포"를 한 번 실행하면 됩니다.

## 로컬에서 보기

```bash
python scripts/build_snapshot.py
cd site && python -m http.server 8000
```

※ 지표와 신호는 투자 참고용이며 매수·매도 권유가 아닙니다.
