*** Settings ***
Documentation       Start the service with an Excel client on a fresh copy of test data.

Library             ExcelFixture.py
Resource            service_setup.robot


*** Variables ***
${excel_sync_context}
...                         {"iTBProject": "car_config", "statusAttribute": "status", "priorityAttribute": "priority", "classAttribute": "class", "udaSyncOptions": {"attributes": "DMS", "isOpen": "DMS"}}
${principal}                {"username": "admin", "password": "admin"}


*** Keywords ***
Start Excel Defect Service
    [Documentation]    Build the data of ${kind} and serve it; the defect file's path is
    ...    available to every test as ${EXCEL_DEFECT_FILE}.
    [Arguments]    ${kind}
    ${config}=    Prepare Excel Project    ${kind}
    ${defect_file}=    Excel Defect File    ${config}
    Set Suite Variable    ${EXCEL_DEFECT_FILE}    ${defect_file}    children=True
    Start Defect Service    ExcelDefectClient    ${config}

Stop Excel Defect Service
    Stop Defect Service
    Remove Excel Projects

Car Defect Body
    [Documentation]    The request body of a create or update in the car_config project.
    [Arguments]    ${title}    ${status}=New    ${priority}=MustHave    ${class}=Crash
    ${body}=    Catenate    SEPARATOR=
    ...    {"defect": {"title": "${title}", "status": "${status}", "priority": "${priority}",
    ...    "classification": "${class}", "lastEdited": "2026-01-07T07:45:00.000Z",
    ...    "principal": ${principal}}, "syncContext": ${excel_sync_context}}
    RETURN    ${body}
