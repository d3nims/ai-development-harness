# Core-only to Python Profile Migration (제거됨)

이 문서는 성공한 Core-only 설치에 experimental `python` Profile을 추가하던
lifecycle migration 계약을 소유했습니다. 그 migration과 구현 스크립트
(`scripts/migrate_core_to_python_profile.py`)는 Profile 시스템과 함께
제거되었습니다. 설치된 target이 하나도 Profile을 쓰지 않았기 때문입니다
(모두 `selected_profiles: []`). 복원 지점은 CHANGELOG의 Removed 항목에
있습니다.

현재 lifecycle은 Core-only 설치만 다룹니다. 설치 후 단계는
[HARNESS_LIFECYCLE_INSPECTION.md](HARNESS_LIFECYCLE_INSPECTION.md),
[HARNESS_LIFECYCLE_UPDATE.md](HARNESS_LIFECYCLE_UPDATE.md),
[HARNESS_LIFECYCLE_SYNCHRONIZATION.md](HARNESS_LIFECYCLE_SYNCHRONIZATION.md),
[HARNESS_LIFECYCLE_UNINSTALL.md](HARNESS_LIFECYCLE_UNINSTALL.md)를 따릅니다.
기술별 규칙은 target project가 소유하는 project-local adaptation 계층에서
다룹니다.
