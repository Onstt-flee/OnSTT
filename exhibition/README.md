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
- 전시용 8002 API는 기존 FastAPI, SQLite 및 `/judgment`를 재사용한다. 기존 8001 API도 사용할 수 있다.
- 1234의 llama-server 하나가 두 슬롯을 사용한다. 0번은 기존 LoRA로 교정하고, 1번은 요청별 LoRA 비활성 상태에서 발음과 번역을 생성한다. 부팅 때 각 슬롯의 고정 프롬프트를 워밍업한다.
- 정상 문장은 원문을 표시하고 간단한 한·일 피드백을 제공한다. 교정 피드백은 기존 Judgment의 한국어 설명과 실제 편집 내역을 사용한다. 불확실한 판정에는 기존 `/analyze` 경로를 사용한다.
- 단어 RAG 검색, 브라우저 단어장 저장, 문법·예문·오류 패턴 검색 및 기존 분석 기록을 유지한다. 전시용 신속 교정에는 긴 RAG 문맥을 전달하지 않는다.
- 측정치는 연결한 MK3에서 받은 UART 값이다. 문장 교정은 UART 텍스트 처리 시작부터 교정 결과를 화면 상태에 게시할 때까지다. 전체 처리 시간은 녹음 시작부터 후속 분석 완료까지다. 녹음을 제외한 시간은 `logs/launcher.log`의 `processing_ms`에서 확인할 수 있다. 이전 한국어 벤치마크는 화면에 기본값으로 표시되지 않는다.
- `tools/STT_Test_Generator_JP.html`은 파일로 열거나 대시보드에서 열 수 있다. 프로젝트에서 확인한 HTML에는 원본 생성기가 없어 전시용 문장 목록을 함께 제공한다.
- 다른 PC에서는 `config.json`의 WSL 배포판과 바이너리/백엔드 경로를 맞추고 기존 모델과 Python 환경을 준비해야 한다.

## 런처 빌드

Windows .NET Framework 4.x 컴파일러를 WSL에서 호출한다. 소스는 `launcher` 폴더에 있다.

```bash
./launcher/build.sh /tmp/ONSTT_Launcher.exe
```


## 안정 배포본으로 복구

전시 런처의 종료 버튼을 누른 뒤 Windows 바탕화면의 `ONSTT_FINAL_STABLE_*` 폴더 안에 있는 EXE를 실행한다. 서비스 포트가 같으므로 한 버전씩 실행한다.

## 일본어 발음

배포본에 포함된 MeCab/IPADIC이 교정 문장을 형태소 단위로 읽는다. 조사, 접두사와 접미사를 처리한 뒤 가나를 한글로 변환한다. 읽기를 판정할 수 없는 고유명사 등이 있을 때만 발음과 번역을 함께 모델에 요청한다. 평상시 후속 모델 호출은 번역만 출력한다.

Ubuntu 24.04 amd64용 MeCab 배포 의존성을 다시 구성할 때는 빈 작업 폴더에서 `apt-get download mecab libmecab2 mecab-utils mecab-ipadic`로 패키지를 받은 뒤 `tools/prepare-mecab.sh <패키지 폴더> <배포 폴더>/mecab`을 실행한다. 전시 중에는 다운로드 및 관리자 권한이 필요 없다.

`logs/launcher.log`에서 녹음 시작부터 UART 도착, 교정 게시, MeCab, 단어장, 번역, 분석 저장 시간을 구분한다. `logs/correction_api.log`의 Judgment 기록에는 토큰 계산 시간과 이를 제외한 요청 시간이 나온다.
