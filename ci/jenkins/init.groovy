// Jenkins가 켜질 때마다 돈다(ADR-134). install.ps1이 JENKINS_HOME\init.groovy.d\로 복사한다.
// 이미 된 것은 건너뛴다(관리자 계정 · 배포 작업은 처음 한 번만 만든다).
import hudson.plugins.git.BranchSpec
import hudson.plugins.git.GitSCM
import hudson.security.FullControlOnceLoggedInAuthorizationStrategy
import hudson.security.HudsonPrivateSecurityRealm
import hudson.triggers.SCMTrigger
import jenkins.model.Jenkins
import jenkins.model.JenkinsLocationConfiguration
import org.jenkinsci.plugins.workflow.cps.CpsScmFlowDefinition
import org.jenkinsci.plugins.workflow.job.WorkflowJob
import org.jenkinsci.plugins.workflow.job.properties.PipelineTriggersJobProperty

def jenkins = Jenkins.get()

// 1. 관리자 계정(처음 한 번). 비밀번호는 install.ps1이 만든 파일에서 읽는다(화면 · 저장소에 적지 않는다).
def realm = jenkins.securityRealm
if (!(realm instanceof HudsonPrivateSecurityRealm) || realm.allUsers.isEmpty()) {
  def password = new File(jenkins.rootDir, "secrets/oax-admin-password").text.trim()
  def newRealm = new HudsonPrivateSecurityRealm(false)   // 가입 막음
  newRealm.createAccount("admin", password)
  jenkins.securityRealm = newRealm
  def strategy = new FullControlOnceLoggedInAuthorizationStrategy()
  strategy.allowAnonymousRead = false
  jenkins.authorizationStrategy = strategy
}

// 2. 이 PC 하나에서만 빌드한다: 실행기 1개(배포가 겹치지 않게), 에이전트 포트 닫음.
jenkins.numExecutors = 1
jenkins.slaveAgentPort = -1
def location = JenkinsLocationConfiguration.get()
location.url = "http://127.0.0.1:8080/"
location.save()

// 3. 배포 작업. 단계는 저장소의 Jenkinsfile이 정한다(작업 설정은 저장소를 가리키기만 한다).
//    저장소는 이 PC의 git 자격 증명(gh auth setup-git)으로 읽는다. Jenkins가 사용자 계정으로 돌기 때문이다.
def jobName = "oax-deploy"
if (jenkins.getItem(jobName) == null) {
  def scm = new GitSCM(
      GitSCM.createRepoList("https://github.com/sayoun555/outsourcing-ax-v2.git", null),
      [new BranchSpec("*/main")], null, null, [])
  def flow = new CpsScmFlowDefinition(scm, "Jenkinsfile")
  flow.lightweight = true
  def job = jenkins.createProject(WorkflowJob, jobName)
  job.definition = flow
  job.description = "main 푸시 → 시험 → 빌드 → 무중단 배포(ADR-134). 단계는 저장소의 Jenkinsfile"
  // Jenkinsfile의 triggers와 같다. Jenkinsfile을 한 번 읽기 전에도 1분마다 보게 작업에도 둔다.
  job.addProperty(new PipelineTriggersJobProperty([new SCMTrigger("* * * * *")]))
  job.save()
}

jenkins.save()
