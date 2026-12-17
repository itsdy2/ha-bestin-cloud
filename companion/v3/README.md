# Bestin Cloud · Smart Home 3.0

[ACOPS1206/ha-bestin-cloud](https://github.com/ACOPS1206/ha-bestin-cloud/tree/110af80db74604c9e5748de0c7573ce2377ccbbf)의 0.1.0 통합과 테스트를 포함합니다. 저작권 © 2026 ACOPS1206. [MIT 라이선스](LICENSE).

1. bestin-cloud-3.0.zip을 HA 설정 폴더에 풀어 custom_components/bestin_cloud/manifest.json을 확인한 후 HA를 재시작합니다. 기존 bestin 폴더와 함께 사용할 수 있습니다.
2. 설정 → 기기 및 서비스 → 통합 구성요소 추가 → Bestin Cloud를 선택합니다. 3.0 계정 또는 회원 번호와 갱신 토큰을 사용합니다. 2.0 UUID는 가져오지 않습니다.
3. 비밀번호는 로그인에만 사용하고 갱신 토큰은 HA에 저장합니다. 복구용 백업을 안전하게 보관하세요. 기기 ID는 자동 검색을 위해 비워둘 수 있습니다.
4. MQTT는 해당 계정의 정확한 토픽을 아는 경우에만 설정하세요. 비워두면 정기 조회를 사용합니다. 2.0 로컬 브리지와 별도로 동작합니다.

파일 설치만으로 계정이 연결되지는 않습니다. 제거하려면 3.0 구성 항목을 먼저 삭제하고 bestin_cloud 폴더만 제거한 뒤 HA를 재시작합니다.
