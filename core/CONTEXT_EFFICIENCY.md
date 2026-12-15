# Context and Token Efficiency

subagent에 위임하거나, 얼마나 넓게 읽고 검증할지 판단할 때 읽습니다. token
절약은 안전, 검증, 전달 품질을 낮추는 이유가 될 수 없습니다.

## Subagent Delegation

- 작은 작업은 하나의 agent가 조사, 구현, focused validation까지 맡습니다.
- 여러 agent는 구현과 독립 review, 보안과 기능 검토, 겹치지 않는 병렬 조사처럼
  실제 독립성이 있을 때만 씁니다. 같은 context를 여러 agent가 다시 읽는 역할
  나누기는 하지 않습니다.
- 위임할 때는 필요한 배경만 주고, 결과는 raw log 대신 다음 단계에 필요한 사실과
  근거만 받습니다. primary agent는 결과를 좌우하는 결론만 다시 확인합니다.
- 도구가 model 지정을 지원하면 그 일을 해낼 수 있는 가장 낮은 등급을
  지정합니다: 찾기·읽기·목록은 가장 가벼운 등급, 정해진 내용을 옮기거나 쓰는
  일은 중간 등급, 분석·설계·수정처럼 판단이 필요한 일은 primary agent와 같은
  등급.

## When to Read and Check More

다음 경우에는 token보다 완전성을 우선해 더 넓게 읽고, 더 검증하고, 독립
review를 고려합니다. 애매하면 넓히는 쪽을 고르고 그 이유를 보고에 남깁니다.

- [core/WORKFLOW_ROUTING.md](WORKFLOW_ROUTING.md)의 High-risk trigger에 해당할 때
- 근거가 서로 충돌하거나, 변경 범위가 예상보다 넓어지거나, 실패 원인이 처음
  조사 범위 밖에 있을 때

## Fixed Limits

파일 수, 읽는 줄 수, 명령 수, token 예산, 보고 길이 같은 고정 수치 상한은
generic Core 규칙으로 두지 않습니다. 필요하면 project-local authority나 task
prompt가 그 범위에만 적용되는 값으로 정합니다. task 계약에 어떤 섹션과 context가
필요한지는
[prompt-engineering/AUTHORING_STANDARD.md](../prompt-engineering/AUTHORING_STANDARD.md)가
소유합니다.
