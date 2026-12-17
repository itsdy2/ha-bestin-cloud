# BESTIN IPARK Cloud

한국 BESTIN / 현대 IPARK 월패드용 Home Assistant 커스텀 통합입니다. [dlxmax/ha-bestin-fork](https://github.com/dlxmax/ha-bestin-fork)를 포크해 **IPARK 스마트홈 클라우드 2.0 등록과 엘리베이터 호출**을 개선했습니다.

- **HA 안에서 기기 등록**: 단지 선택 → 동·호·기기 이름 → 월패드 인증번호 → 완료. Colab이나 UUID 복사가 필요 없습니다.
- **엘리베이터 상향·하향 호출 버튼**: 공식 앱의 사용자 API로 호출합니다. 월패드 IP 입력이 필요 없습니다.
- **출입문별 공동현관 열기 버튼**: 지원 단지의 출입문 목록을 조회해 로비폰 이름별 버튼을 만듭니다.
- 기존 UUID와 조명·난방 제어, IP 기반 엘리베이터 위치·방향 센서는 유지합니다.

## 1.7.0

- HA에서 지원하는 경우 부모 기기 ID를 DeviceInfo 생성 시 전달합니다. 기존 UUID 및 엔티티 ID는 유지합니다.
- 2.0 엘리베이터 양방향은 하나의 호출로, 공동현관은 문별로 중복 요청을 차단합니다. 처리 중과 완료 후 10초 동안 적용하며 실패도 포함합니다. 호출 성공만으로 현재 층을 알 수는 없습니다.
- 허브 진단에서 전체 상태 조회 결과와 마지막 성공 시간을 확인합니다. 일부 조회 실패 시 이전 성공 시간을 유지합니다. 요청 수, HTTP·통신 오류, 실패한 조회와 중복 차단 수는 통합을 다시 로드하면 초기화됩니다.
- 단지가 dimming_light 또는 dimming_livinglight를 제공하면 밝기를 지원합니다. 최대값 미제공 시 10단계로 시작하고 10 초과 값 수신 시 100단계로 전환합니다. 실제 단지의 단계와 다를 수 있습니다.
- 개발자 도구 → 작업 → bestin.turn_off_room_lights에서 구성 항목, 종류(light 또는 livinglight), 방 번호(거실은 1)를 선택합니다. 조회된 그룹만 일괄 소등하고 상태를 다시 읽습니다.
- 선택 사항인 2.0 MQTT는 HA MQTT에 연결된 외부 브리지가 필요합니다. 옵션의 status_mqtt_topic에 단일 토픽을 지정합니다. 보관 메시지는 무시하고 내용과 무관하게 상태를 다시 조회합니다. 알림에 의한 조회는 최소 30초 간격입니다. 비워 두면 정기 조회만 사용합니다.

### Smart Home 3.0

[Bestin Cloud 설치 및 계정 설정](companion/v3/README.md)을 참고하세요. 릴리스의 bestin-cloud-3.0.zip은 별도 설치 파일입니다. 기본 HACS 설치는 2.0용 bestin만 관리합니다.

## 1.6.0

기존 UUID 연결은 그대로 사용합니다. 새 연결은 스마트홈 2.0에서 월패드 인증, 기존 UUID, 계정 로그인 중 선택합니다. 계정 방식은 토큰 갱신에 필요한 아이디와 비밀번호를 HA 구성 항목에 저장합니다. 2.0 계정의 재인증은 같은 단지와 계정의 비밀번호만 갱신합니다.

- 환기 풍량은 단지가 보고한 기기 이름으로 전송합니다. 방별 난방은 기능 목록의 `division`과 설정 온도 단위를 따릅니다.
- 에너지는 지원 단지에서 시작 시 한 번, 이후 매시 10분에 조회합니다. 전기는 동일 평형, 나머지는 단지 평균과 비교합니다.
- 외출 방범은 현재 상태 확인 후 설정할 수 있습니다. 해제는 월패드에서 합니다.
- 차량 입출차는 기본으로 꺼져 있습니다. 통합 설정에서 정기 조회 또는 2분 간격을 선택할 수 있습니다. 첫 조회는 기존 기록을 이벤트로 보내지 않습니다. 이후 `bestin_car` 이벤트와 로그북에 차량 번호, 위치, 시각이 포함될 수 있습니다. 정기 조회는 최근 20건, 2분 조회는 최근 5건을 읽습니다.
- 스마트홈 2.0의 정기 조회는 기본 30분입니다. 공동현관 목록과 엘리베이터 지원 여부는 시작 시 확인합니다. 화면 조회와 겹치면 성공한 기능을 제외한 나머지를 정기 조회에서 읽습니다. 서버가 거절한 명령은 HA에 오류로 알리고 자동 재전송하지 않습니다.

[독립적인 BESTIN 3.0 진단 도구](tests/bestin3_probe.py)는 통합 설치 파일에 포함되지 않습니다. 3.0 기기 제어 지원과 별개입니다.

[![HACS 저장소 추가](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=itsdy2&repository=ha-bestin-cloud&category=integration)

## 설치

1. HACS → 사용자 지정 저장소에 `https://github.com/itsdy2/ha-bestin-cloud`, 종류 **통합(Integration)** 을 추가합니다.
2. **BESTIN IPARK Cloud**를 다운로드하고 HA를 재시작합니다.
3. 설정 → 기기 및 서비스 → 통합 추가 → **BESTIN IPARK Cloud**를 선택합니다.
4. **IPARK 스마트홈 연동 → version2.0 → 월패드 인증으로 새 기기 등록**을 선택합니다.
5. 단지·동호수를 입력하고, 월패드에서 **설정 → 모바일 기기 등록 → 등록** 화면을 연 뒤 제출합니다. 월패드의 인증번호를 HA에 입력하면 됩니다.

**기존 BESTIN 사용자:** HA 백업 후 기존 HACS 저장소를 이 저장소로 교체하고 다운로드·재시작하세요. 기존 HA 통합 설정을 삭제하지 마세요. 같은 `bestin` 도메인이므로 두 저장소의 파일을 동시에 설치하면 안 됩니다. 기존 UUID와 장치 ID를 유지합니다.

[등록·오류 복구·엘리베이터 사용 안내](guide/cloud.md) · [변경 내역](CHANGELOG.md)

### 화면을 열 때 상태 갱신

Smart Home 2.0 클라우드 연결에서 조명·냉난방 요약 또는 환기 기기 상세를 열 때 상태를 갱신할 수 있습니다. [`frontend/bestin-dashboard-refresh.js`](frontend/bestin-dashboard-refresh.js)를 HA의 `/config/www/`에 복사하고 기존 `frontend` 설정에 다음 항목을 추가한 뒤 HA를 재시작합니다.

```yaml
frontend:
  extra_module_url:
    - /local/bestin-dashboard-refresh.js
```

정기 조회는 설정한 간격으로 실행됩니다. 화면을 열어 요청하는 추가 조회는 정기·추가 조회를 합쳐 최근 5분 이내에 시도했거나 이미 조회 중이면 건너뜁니다. 서버가 제공하는 조명·난방·환기 상태만 읽습니다.

## 검증 범위

1.6.0은 설치본으로 오프라인 회귀 테스트를 통과했습니다. 이전 버전에서는 한 세대에서 월패드 등록, 조명 상태 조회, 월패드 IP 없이 엘리베이터 하향 호출을 확인했습니다. 단지 서버와 권한에 따라 지원이 달라집니다.

일반 호출 버튼에서는 층수, 방향, 도착 여부를 확인할 수 없습니다. 기존 IP 기반 위치 센서는 별도 관리자 스트림 접근 권한이 필요하며 정상 작동을 보장하지 않습니다. 공동현관과 외출 방범은 실제 동작을 요청하는 기능입니다. 자동화에 연결하기 전에 대상을 확인하세요.

## 개발 및 출처

Python 3.12 이상: `pip install -r requirements-test.txt` 후 `python scripts/test_offline.py`.

원본 [lunDreame/ha-bestin](https://github.com/lunDreame/ha-bestin), 기반 포크 [dlxmax/ha-bestin-fork](https://github.com/dlxmax/ha-bestin-fork)에 감사드립니다. 기준 커밋은 `3bf492aa6a53ff0c18a5839492f24947b6bb2efa`입니다. 원본의 다른 기능 안내는 [README-upstream.md](README-upstream.md), 저작권·라이선스 안내는 [ABOUT.md](ABOUT.md)에 유지했습니다.
