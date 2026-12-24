// main에 푸시되면 이 PC(Windows)의 Jenkins가 돌린다(ADR-134). 설치 · 설정: ci/jenkins/README.md
//
// 시험 → 빌드 → 운영 폴더 맞추기 → 무중단 배포. 앞 단계가 실패하면 뒤는 돌지 않고, 지금 컨테이너는
// 그대로다. 결과는 GitHub 커밋 상태(jenkins/deploy)로 남긴다: 맥북 · 휴대폰에서 커밋 옆 ✓ · ✗로 본다.
//
// bat 줄에는 영어만 쓴다(cmd가 한글을 깨뜨린다). 한글 안내는 ci/*.ps1(UTF-8 BOM) 안에 둔다.
pipeline {
  agent any
  options {
    disableConcurrentBuilds()
    timestamps()
    timeout(time: 3, unit: 'HOURS')
    buildDiscarder(logRotator(numToKeepStr: '50'))
  }
  triggers {
    pollSCM('* * * * *')   // 1분마다 main을 본다. 웹훅을 받으려면 Jenkins를 인터넷에 열어야 해서 쓰지 않는다
  }
  environment {
    // 운영 폴더(compose.yaml · .env · data)는 %USERPROFILE%\projects\outsourcing-ax-v2 다.
    // Jenkins가 사용자 계정으로 돌아 bat의 %USERPROFILE%이 그 계정 폴더다(ci/jenkins/README.md).
    LIVE_SUBDIR = 'projects\\outsourcing-ax-v2'
    GITHUB_REPO = 'sayoun555/outsourcing-ax-v2'
  }
  stages {
    stage('Notify') {
      steps {
        bat 'chcp 65001 >nul &&powershell -NoProfile -ExecutionPolicy Bypass -File ci\\github-status.ps1 -State pending'
      }
    }
    stage('Test') {
      // 지금 이미지(oax:local)에서 이 커밋의 소스로 시험 · 린트 · 포맷을 본다.
      // - 소스는 컨테이너 안(/tmp/w)으로 복사해 돌린다. Windows 폴더를 그대로 꽂으면 파일 읽기가 느려 35% 더 걸렸다.
      // - pytest-xdist 일꾼 8개: 시간 대부분이 브라우저 시험의 기다림이라 나눠 돌리면 줄어든다(8분 34초 → 약 1분 30초).
      //   운영 컨테이너도 같은 CPU를 쓰므로 12개를 다 쓰지 않는다.
      // - 의존성 캐시와 가상 환경은 Docker 볼륨에 남겨 두 번째부터는 받지 않는다.
      steps {
        bat '''
          docker run --rm --user 0 -v oax-ci-uv-cache:/c1 -v oax-ci-venv:/c2 --entrypoint chown oax:local 1000:1000 /c1 /c2 || exit /b 1
          docker run --rm -v "%WORKSPACE%:/src:ro" -v oax-ci-uv-cache:/home/oax/.cache/uv -v oax-ci-venv:/home/oax/ci-venv -e UV_PROJECT_ENVIRONMENT=/home/oax/ci-venv -e UV_CACHE_DIR=/home/oax/.cache/uv -e UV_LINK_MODE=copy --entrypoint sh oax:local -c "mkdir /tmp/w && cd /src && tar cf - --exclude=./.git . | tar xf - -C /tmp/w && cd /tmp/w && uv sync --frozen -q && uv run --no-sync pytest -q -p no:cacheprovider -n 8 --dist worksteal && uv run --no-sync ruff check src tests && uv run --no-sync ruff format --check src tests"
        '''
      }
    }
    stage('Build') {
      // 이 커밋 그대로(운영 폴더에서 고치던 파일은 섞이지 않는다) 이미지를 만든다. 층 캐시는 함께 쓴다.
      steps {
        bat 'docker build -t oax:local "%WORKSPACE%"'
      }
    }
    stage('Sync live folder') {
      // compose.yaml · config · Caddyfile이 이 커밋과 같아지도록 운영 폴더를 빨리 감기한다.
      steps {
        bat 'chcp 65001 >nul &&powershell -NoProfile -ExecutionPolicy Bypass -File ci\\sync-live.ps1 -LiveDir "%USERPROFILE%\\%LIVE_SUBDIR%" -Commit %GIT_COMMIT%'
      }
    }
    stage('Deploy') {
      // 돌던 AI 초안 · 크롤링 · 지원이 끝나길 기다렸다가 그린 → 블루 → 스케줄러 순으로 바꿔 끼운다.
      steps {
        bat 'chcp 65001 >nul &&powershell -NoProfile -ExecutionPolicy Bypass -File "%USERPROFILE%\\%LIVE_SUBDIR%\\scripts\\deploy.ps1" -SkipBuild'
      }
    }
  }
  post {
    success {
      bat 'chcp 65001 >nul &&powershell -NoProfile -ExecutionPolicy Bypass -File ci\\github-status.ps1 -State success'
    }
    unsuccessful {
      bat 'chcp 65001 >nul &&powershell -NoProfile -ExecutionPolicy Bypass -File ci\\github-status.ps1 -State failure'
    }
  }
}
