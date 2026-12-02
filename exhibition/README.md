# ONSTT 전시 런처 유지보수 안내

전시 진행자는 [ONSTT 전시회 사용설명서](../README.md)를 참고하세요. Windows 배포 폴더의 `README.md`에는 저장소 루트 사용설명서를 복사합니다.

## 동작 범위

- UART 115200 8N1, `?` 상태 조회, `S` 녹음, `E` 종료. `TEXT` 조각을 `PERF`까지 수집한다.
- 전시용 8002 API는 기존 FastAPI, SQLite 및 `/judgment`를 재사용한다. 기존 8001 API도 사용할 수 있다.
- 1234의 llama-server 하나가 두 슬롯을 사용한다. 0번은 기존 LoRA로 교정하고, 1번은 요청별 LoRA 비활성 상태에서 번역을 생성한다. MeCab에서 읽기를 확인할 수 없을 때는 발음도 함께 생성한다. 부팅 때 각 슬롯의 고정 프롬프트를 워밍업한다.
- 정상 문장은 원문을 표시하고 간단한 한·일 피드백을 제공한다. 교정 피드백은 기존 Judgment의 한국어 설명과 실제 편집 내역을 사용한다. 불확실한 판정에는 기존 `/analyze` 경로를 사용한다.
- 단어 RAG 검색, 브라우저 단어장 저장, 문법·예문·오류 패턴 검색 및 기존 분석 기록을 유지한다. 전시용 신속 교정에는 긴 RAG 문맥을 전달하지 않는다.
- 측정치는 연결한 MK3에서 받은 UART 값이다. 문장 교정은 UART 텍스트 처리 시작부터 교정 결과를 화면 상태에 게시할 때까지다. 전체 처리 시간은 MK3 녹음 종료 신호부터 최종 발음·번역을 화면에 표시할 때까지다. 음성 입력과 모델 로딩은 별도이며, 최초 로딩 시간은 내부 런처 로그에 기록한다. 이전 한국어 벤치마크는 화면에 기본값으로 표시되지 않는다.
- `tools/STT_Test_Generator_JP.html`은 파일로 열거나 대시보드에서 열 수 있다. 전시용 문장 목록을 포함한다.
- 다른 PC에서는 `config.json`의 WSL 배포판과 바이너리/백엔드 경로를 맞추고 기존 모델과 Python 환경을 준비해야 한다.

## 런처 빌드

Windows .NET Framework 4.x 컴파일러를 WSL에서 호출한다. 소스는 `launcher` 폴더에 있다.

```bash
./exhibition/launcher/build.sh /tmp/ONSTT_Launcher.exe
```


## 안정 배포본으로 복구

전시 런처의 종료 버튼을 누른 뒤 Windows 바탕화면의 `ONSTT_FINAL_STABLE_*` 폴더 안에 있는 EXE를 실행한다. 서비스 포트가 같으므로 한 버전씩 실행한다.

## 일본어 발음

배포본에 포함된 MeCab/IPADIC이 교정 문장을 형태소 단위로 읽는다. 조사, 접두사와 접미사를 처리한 뒤 가나를 한글로 변환한다. 읽기를 판정할 수 없는 고유명사 등이 있을 때만 발음과 번역을 함께 모델에 요청한다. 평상시 후속 모델 호출은 번역만 출력한다.

Ubuntu 24.04 amd64용 MeCab 배포 의존성을 다시 구성할 때는 빈 작업 폴더에서 `apt-get download mecab libmecab2 mecab-utils mecab-ipadic`로 패키지를 받은 뒤 `exhibition/tools/prepare-mecab.sh <패키지 폴더> <배포 폴더>/mecab`을 실행한다. 전시 중에는 다운로드 및 관리자 권한이 필요 없다.

`logs/launcher.log`에서 녹음 시작부터 UART 도착, 녹음 종료부터 최종 결과 게시, 교정 게시, MeCab, 단어장, 번역, 분석 저장 시간을 구분한다. `logs/correction_api.log`의 Judgment 기록에는 토큰 계산 시간과 이를 제외한 요청 시간이 나온다.
