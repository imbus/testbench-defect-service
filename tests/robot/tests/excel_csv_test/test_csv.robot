*** Settings ***
Documentation       The blank line before the data must not shift a write onto the wrong defect.
...                 The tests run in order: each one starts from what the one before left.

Library             ../../resources/APIKeywords.py
Library             ../../resources/ExcelFixture.py
Library             Collections
Resource            ../../resources/excel_service.resource


*** Variables ***
${project}          csv_project
${sync_context}     {"iTBProject": "csv_project", "statusAttribute": "status"}


*** Test Cases ***
Both Defects Are Read
    ${response}=    Get Project Defects    project=${project}    body=${sync_context}
    ${ids}=    Evaluate    [defect["id"] for defect in $response.json()["value"]]
    Should Be Equal    ${ids}    ${{["B1", "B2"]}}

Update Changes The Right Line
    ${body}=    Csv Defect Body    Second, changed
    ${response}=    Put Project Defect Update    project=${project}    defect_id=B2    body=${body}
    Should Not Be Empty    ${response.json()["successes"]}
    ${lines}=    Delimited Lines    ${EXCEL_DEFECT_FILE}
    Should Be Equal    ${lines}[1]    ${{[]}}
    Should Be Equal    ${lines}[2][1]    First
    Should Be Equal    ${lines}[3][1]    Second, changed

Delete Removes Its Own Line And Keeps The Blank One
    ${body}=    Csv Defect Body    First
    ${response}=    Post Project Defect Delete    project=${project}    defect_id=B1    body=${body}
    Should Not Be Empty    ${response.json()["successes"]}
    ${lines}=    Delimited Lines    ${EXCEL_DEFECT_FILE}
    ${ids}=    Evaluate    [line[0] if line else "" for line in $lines]
    Should Be Equal    ${ids}    ${{["id", "", "B2"]}}

Create Appends After The Last Defect
    ${body}=    Csv Defect Body    Third
    ${response}=    Post Project Defect Create    project=${project}    body=${body}
    Should Be Equal    ${response.json()["value"]}    B3
    ${lines}=    Delimited Lines    ${EXCEL_DEFECT_FILE}
    ${ids}=    Evaluate    [line[0] if line else "" for line in $lines]
    Should Be Equal    ${ids}    ${{["id", "", "B2", "B3"]}}


*** Keywords ***
Csv Defect Body
    [Arguments]    ${title}    ${status}=Open
    ${body}=    Catenate    SEPARATOR=
    ...    {"defect": {"title": "${title}", "status": "${status}", "priority": "", "classification": "",
    ...    "lastEdited": "2026-01-07T07:45:00.000Z", "principal": ${principal}},
    ...    "syncContext": ${sync_context}}
    RETURN    ${body}
