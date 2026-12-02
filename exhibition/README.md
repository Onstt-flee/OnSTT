# ONSTT 전시 시스템

이 패키지는 이 노트북의 Ubuntu-24.04 WSL, 기존 `Onstt-backend` 가상환경, llama-server, Qwen3 GGUF와 Judgment LoRA를 사용하는 배포본이다. Windows에서 `ONSTT_Launcher.exe`를 더블클릭한다. 외부 다운로드 없이 로컬 HTTP와 Windows COM 포트를 사용한다.

## 전시 실행

1. 별도 제공되는 MK3 일본어 고정 인식 커널을 테스트 SD에 설정하고 Pi 5에 전원을 연결한다. 검증된 한국어 SD/이미지는 복구용으로 보관한다.
2. 3.3 V USB-TTL 장치의 RX/TX/GND를 MK3 배선 기준에 맞춰 연결한다. 기존 UART 제어창이 해당 COM을 열고 있으면 닫는다.
3. 런처에서 `auto` 또는 실제 COM 포트를 선택한다. 자동 모드는 MK3 응답을 수신한 포트에 연결한다. 다른 직렬 장치가 연결되어 있으면 수동 COM 선택을 권장한다.
4. 대시보드가 열리면 테스트 문장을 선택하고 녹음을 시작한다. 종료를 누르거나 최대 15초가 지나면 MK3가 인식한다. 교정 결과 뒤에 발음과 번역이 표시된다.
5. 런처에서 재시작하거나 종료한다. 기존에 구동 중인 서비스를 발견하면 재사용하며, 해당 서비스의 수명은 기존 운영 환경에서 관리한다.

`logs/launcher.log`에는 시작과 Python 연동 오류가, `logs/llm.log` 및 `logs/api.log`에는 런처가 시작한 서버의 출력이 저장된다. 포트 충돌과 시작 실패는 런처와 대시보드에 표시된다.

## 동작 범위

- UART 115200 8N1, `?` 상태 조회, `S` 녹음, `E` 종료. `TEXT` 조각을 `PERF`까지 수집한다.
- 기존 FastAPI의 세션, 발화, 분석 API를 사용한다. Judgment API는 기존 백엔드에서 제공하며 대시보드의 교정 요청은 8002에서 같은 FastAPI 코드와 SQLite DB를 사용한다. 기존 Judgment는 1234를 유지하며, 교정·발음·번역은 동일한 Qwen GGUF를 재사용하는 1237의 8,192토큰 모델로 처리한다. 기존 1234 서버의 2,048토큰 문맥에서는 실측 교정 프롬프트가 HTTP 400을 반환했다.
- RAG 단어 검색은 기존 `vocab_retriever`와 기존 사전을 사용한다. 대시보드의 저장한 단어는 이 브라우저의 로컬 저장소에 보관한다.
- 측정치는 연결한 MK3에서 받은 UART 값이다. 문장 교정은 FastAPI 분석 요청 소요 시간이며, 전체 처리 시간은 녹음 시작 버튼부터 번역 완료 또는 분석 오류까지다. 이전 한국어 벤치마크는 화면에 기본값으로 표시되지 않는다.
- `tools/STT_Test_Generator_JP.html`은 파일로 열거나 대시보드에서 열 수 있다. 프로젝트에서 확인한 HTML에는 원본 생성기가 없어 전시용 문장 목록을 함께 제공한다.
- 다른 PC에서는 `config.json`의 WSL 배포판과 바이너리/백엔드 경로를 맞추고 기존 모델과 Python 환경을 준비해야 한다.

## 런처 빌드

Windows .NET Framework 4.x 컴파일러를 WSL에서 호출한다. 소스는 `launcher` 폴더에 있다.

```bash
./launcher/build.sh /tmp/ONSTT_Launcher.exe
```
