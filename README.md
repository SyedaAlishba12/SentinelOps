# SentinelOps



**Self-Healing DevOps Agent for Digital Banking**



SentinelOps is an agentic AI-powered DevOps monitoring and recovery system designed for a simulated digital banking environment.



The system detects service failures, investigates incidents, proposes recovery actions, enforces predefined safety policies, requests human approval when required, executes authorized actions, and verifies service recovery.



## 1. Project Overview



Traditional DevOps environments often require engineers to manually investigate and resolve service failures.



SentinelOps explores how AI agents can assist with incident management while maintaining human control over sensitive recovery operations.



The system combines AI-driven reasoning with deterministic safety mechanisms.



### Main objectives



\- Automatically detect service failures.

\- Investigate incidents using diagnostic tools.

\- Generate recovery proposals using AI agents.

\- Enforce fixed recovery policies.

\- Require human approval for sensitive actions.

\- Execute authorized recovery actions.

\- Verify whether services have recovered.

\- Maintain persistent incident and approval records.

\- Compare agentic recovery against traditional baseline recovery.



## 2. System Architecture



The SentinelOps workflow follows these stages:



1\. **Monitor:** Detects abnormal service behaviour and generates an incident alert.

2\. **Supervisor:** Coordinates the incident workflow using LangGraph.

3\. **Diagnoser Agent:** Investigates the incident using read-only diagnostic tools.

4\. **Remediator Agent:** Generates a proposed recovery action.

5\. **Policy Engine:** Evaluates the proposal against predefined recovery rules.

6\. **Approval Service:** Requests human approval when required.

7\. **Executor:** Performs authorized recovery actions.

8\. **Recovery Verification:** Checks whether the affected service has returned to a healthy state.

9\. **Database:** Stores incident, approval, and recovery information.



### Architecture flow



```text

Banking Services

&#x20;      |

&#x20;      v

&#x20;   Monitor

&#x20;      |

&#x20;      v

&#x20;  Supervisor

&#x20;      |

&#x20;      v

&#x20;Diagnoser Agent

&#x20;      |

&#x20;      v

&#x20;Remediator Agent

&#x20;      |

&#x20;      v

&#x20;  Policy Engine

&#x20;      |

&#x20;      v

&#x20;Human Approval (if required)

&#x20;      |

&#x20;      v

&#x20;    Executor

&#x20;      |

&#x20;      v

&#x20;Recovery Verification

&#x20;      |

&#x20;      v

&#x20;  SQLite Database

```



## 3. Simulated Banking Environment



The project uses a simulated digital banking environment consisting of:



| Service | Purpose |

|---|---|

| Banking API | Handles banking operations |

| PostgreSQL | Stores banking application data |

| Redis | Provides caching and supporting services |

| Payment Worker | Processes background payment operations |



Docker is used to run the banking services in a controlled environment.



## 4. Technology Stack



| Technology | Purpose |

|---|---|

| Python 3.12 | Backend development |

| FastAPI | API services |

| LangGraph | Agent workflow orchestration |

| Gemini | AI-powered diagnosis and remediation reasoning |

| Streamlit | Monitoring and approval dashboard |

| Docker | Containerized banking environment |

| PostgreSQL | Banking application database |

| Redis | Supporting caching service |

| SQLite | Incident and approval persistence |

| Pydantic | Data validation and shared schemas |

| Pytest | Automated testing |



## 5. Main System Components



### Supervisor



Coordinates the complete incident lifecycle, manages workflow state, applies recovery policies, and handles approval decisions.



### Diagnoser Agent



Investigates incidents using available diagnostic information, including:



\- Service logs

\- Metrics

\- Health checks

\- Container information

\- Configuration information

\- Previous incidents

\- Operational runbooks



The Diagnoser operates with read-only access.



### Remediator Agent



Generates recovery proposals based on the diagnosis and available operational knowledge.



The Remediator cannot directly execute recovery actions.



### Policy Engine



Enforces predefined recovery rules.



The policy follows a default-deny approach, meaning that actions not explicitly permitted are rejected.



### Approval Service



Provides an API for reviewing and approving recovery proposals.



Sensitive actions require human approval before execution.



### Executor



Executes authorized recovery actions after verifying the applicable policy and approval requirements.



Approvals are consumed to prevent unauthorized reuse.



### Recovery Verification



Performs deterministic health checks after recovery actions to determine whether the affected service has returned to a healthy state.



### Dashboard



Provides a Streamlit-based interface for viewing incidents, recovery proposals, approval requests, and workflow outcomes.



### Database



Uses SQLite to persist SentinelOps incident records, diagnoses, remediation proposals, approval decisions, and recovery information.



## 6. Safety and Human Oversight



SentinelOps separates AI reasoning from action execution.



The system includes the following safeguards:



\- Default-deny recovery policy.

\- Read-only diagnostic tools.

\- Proposal-only remediation agents.

\- Human approval for sensitive recovery actions.

\- Validation before execution.

\- One-time approval consumption.

\- Deterministic recovery verification.

\- Persistent incident records.



AI agents do not receive unrestricted access to Docker or direct authority to execute recovery actions.



## 7. Project Structure



The main project components are organized as follows:



```text

SentinelOps/

â”‚

â”œâ”€â”€ banking/

â”œâ”€â”€ dashboard/

â”œâ”€â”€ monitor/

â”œâ”€â”€ supervisor/

â”œâ”€â”€ executor/

â”œâ”€â”€ sentinel\_database/

â”œâ”€â”€ contracts/

â”œâ”€â”€ infrastructure/

â”œâ”€â”€ chaos/

â”œâ”€â”€ experiments/

â”œâ”€â”€ scripts/

â”œâ”€â”€ tests/

â”œâ”€â”€ docs/

â”‚

â”œâ”€â”€ requirements.txt

â”œâ”€â”€ commands.txt

â”œâ”€â”€ .gitignore

â””â”€â”€ README.md

```



## 8. Installation and Setup



### Prerequisites



Install the following software before running the project:



\- Python 3.12.10

\- Docker Desktop

\- Git

\- PowerShell

\- A configured Gemini API key for AI-powered workflows



### Clone the repository



```powershell

git clone https://github.com/SyedaAlishba12/SentinelOps.git

cd SentinelOps

```



### Create a virtual environment



```powershell

py -3.12 -m venv .venv

```



### Activate the virtual environment



```powershell

.\\.venv\\Scripts\\Activate.ps1

```



### Install dependencies



```powershell

python -m pip install --upgrade pip

pip install -r requirements.txt

```



### Environment configuration



Configure the required environment variables and API credentials before starting the application.



Do not commit API keys, passwords, or private environment files to GitHub.



## 9. How to Run the Project



Detailed startup instructions are provided in:



`commands.txt`



The project supports two separate demonstration modes.



### Teacher Demo



The teacher demonstration uses prepared incident records to present the SentinelOps dashboard and approval workflow.



| Component | Port |

|---|---|

| Teacher Dashboard | 8503 |

| Teacher Approval API | 8002 |



The teacher demonstration uses a separate demonstration database.



The live monitoring script is not required for this demonstration.



### Main Live Testing



The main live testing environment runs the banking services and live incident monitoring workflow.



| Component | Port |

|---|---|

| Main Dashboard | 8502 |

| Approval API | 8001 |

| Banking API | 8000 |



The live monitor detects incidents from the running banking environment and initiates the SentinelOps workflow.



### Sample Dashboard



The sample dashboard is available on port 8501 for viewing sample dashboard data.



### Important



\- Start Docker Desktop before running the banking services.

\- Activate the Python virtual environment in each required PowerShell window.

\- Run the dashboard, approval API, and live monitor in separate PowerShell windows.

\- Follow the appropriate section of `commands.txt` for the selected demonstration.

\- Prepared demonstration databases and runtime data may need to be generated or configured separately on a new machine.



## 10. Testing



The project includes automated tests covering:



\- Shared data contracts.

\- Supervisor orchestration.

\- Recovery policy enforcement.

\- Approval API.

\- Approval persistence.

\- Executor authorization.

\- Agent integration.

\- Incident workflow.

\- Recovery verification.

\- Full-system integration.



### Run all tests



```powershell

pytest tests/ -q

```



The integrated system has undergone automated testing, readiness checks, workflow integration testing, and live incident demonstrations.



## 11. Experimental Evaluation



The project evaluates SentinelOps against a traditional baseline recovery approach.



The experiments examine:



\- Run success rate.

\- Incident recovery success rate.

\- Escalation rate.

\- Detection time.

\- Diagnosis time.

\- Recovery time.

\- Approval waiting time.

\- Tool calls.

\- Retry counts.

\- Diagnosis accuracy.



### Experiment files



```text

experiments/summary.csv

experiments/summary.md

```



These files contain the aggregated experimental results.



### Evaluation findings



The experimental results show that SentinelOps can support incident investigation, policy-controlled recovery, and human-in-the-loop decision-making.



However, the agentic approach does not outperform the baseline in every scenario.



Some scenarios require escalation or remain unresolved, demonstrating the limitations of automated recovery and the importance of human oversight.



## 12. Team Responsibilities



| Team Member | Responsibilities |

|---|---|

| Syeda Alishba Khatoon | Team Lead, Supervisor Agent, LangGraph orchestration, policy engine, approval service, integration |

| Ayesha Rehan | Banking application, payment worker, baseline recovery, dashboard |

| Sarosh Waqar | Docker infrastructure, monitoring, chaos testing, executor, experiments |

| Shanza Kanwal | Diagnoser Agent, Remediator Agent, runbooks, persistent database |



## 13. Project Limitations



\- The banking environment is simulated.

\- AI-generated diagnoses and recovery proposals may be incorrect.

\- Recovery is restricted to predefined policy rules.

\- Some incidents require human intervention.

\- External AI service availability may affect agentic workflows.

\- Experimental results depend on the tested scenarios and environment.



## 14. Future Improvements



Potential future improvements include:



\- Expanded diagnostic capabilities.

\- Additional recovery scenarios.

\- Improved agent reasoning.

\- More comprehensive operational runbooks.

\- Enhanced dashboard visualization.

\- Additional evaluation datasets.

\- Improved recovery performance.



## 15. Documentation



Additional project documentation is available in the `docs/` directory.



For complete PowerShell startup commands, refer to `commands.txt`.



\---



**Project:** SentinelOps - Self-Healing DevOps Agent



**Course:** Agentic AI



**Project Domain:** AI-assisted DevOps and Digital Banking



