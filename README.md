# Playstory 사전과제

사용자가 엑셀 생성을 요청하면 즉시 응답을 반환하고,  
백그라운드에서 10만 건의 데이터를 엑셀 파일로 생성하는 비동기 처리 시스템을 구현하는 과제입니다.

## 실행 방법

```bash
docker compose up --build
```

- 화면: http://localhost
- API: http://localhost:8000

## 기술 스택 및 선택 이유

### 기술 스택

- 백엔드: Python, FastAPI, MySQL, openpyxl — `backend/main.py`
- 프론트: HTML, JavaScript (`web/index.html`, `app.js`)
- 인프라: Docker Compose (mysql / backend / web), nginx `/api` 프록시, backend 0.5 CPU / 512MB

### 선택 이유

- Python: 과제 개요에서 Spring Boot 쪽에 2배의 메모리 제한을 둔 것은, Spring Boot와 Python의 기본적인 런타임의 부담이 다르다는 의미로 해석됐다. 같은 기능을 제한된 메모리 안에서 맞추려면, 상대적으로 가벼운 Python으로 과제를 수행하는 것이 좋겠다고 판단했다. 또한, 백엔드와 프론트엔드를 동시에 다루는 과제임으로 한 IDE(VSCode)에서 둘을 동시에 보는 편이 낫다고 생각하여 상대적으로 익숙하지 않은 Python을 최종 채택했다.
- MySQL: DB를 구성하는 데 있어서 복잡한 요구사항이 존재하지 않아 빠른 구현 및 검증을 위해 가장 사용 기간이 길고 익숙한 MySQL을 채택했다. 
- HTML + JS: 구현 목표가 10만 건의 엑셀 데이터를 처리하는 것이기 때문에 프론트엔드의 시각적인 완성도가 크게 중요하지 않다고 느꼈다. 그래서 요구사항 5-2를 만족하는 최소한의 구성(테이블, 버튼)을 위해 정적 HTML + JS를 채택했다.
- SSE: SSE는 상태가 바뀔 때만 서버가 push하므로 호출이 적고 완료/실패가 바로 반영되기 때문에 선택했다.

## 설계 시 고민한 점

요구사항을 충족하지 못하면 설계 의도가 충분히 느껴지지 않을 것이라 생각하여 요구사항 충족을 최우선 목표로 잡았다.
이 과정에서 디자인, 패키지 구조처럼 불필요한 기능 밖 요소는 최대한 줄이고 `main.py` 한 파일, web 정적 3파일, compose 3서비스 정도만 두었다.

구현 요구사항과 가상환경의 스펙 안에서 export 시간을 최대한 줄이는 것에 맞췄다. DB는 `yield_per`로 청크 조회, 엑셀은 openpyxl `write_only`, export는 한 번에 한 건만 돌려 512MB의 메모리와 0.5 CPU 한도를 넘기지 않게 했다. 시드 10만 건은 lifespan에서 배치 insert하고, MySQL 준비 전에는 `/health` 503으로 web 기동 시점을 맞췄다.

결과 확인은 UTC 대신 KST(Asia/Seoul) 로 표시했다. 코드 변경, `docker compose` 재빌드마다 목록이 헷갈리지 않도록, 백엔드 기동 시 `export_jobs`를 TRUNCATE해 job_id를 1부터 다시 쓰고(orders 시드는 유지), 이전 엑셀 파일도 지운다.