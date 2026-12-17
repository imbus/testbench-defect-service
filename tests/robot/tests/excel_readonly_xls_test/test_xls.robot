*** Settings ***
Documentation       A legacy .xls workbook is read, and never written.

Library             ../../resources/APIKeywords.py
Library             ../../resources/ExcelFixture.py
Library             Collections
Resource            ../../resources/excel_service.resource


*** Variables ***
${project}      car_config


*** Test Cases ***
Settings Say Read Only
    ${response}=    Get Settings
    ${json}=    Set Variable    ${response.json()}
    Should Be Equal    ${json["description"]}    Excel - 1.0
    Should Be True    ${json["readonly"]}

The Six Sample Defects Are Read Without A Complaint
    ${response}=    Get Project Defects    project=${project}    body=${excel_sync_context}
    ${json}=    Set Variable    ${response.json()}
    ${ids}=    Evaluate    [defect["id"] for defect in $json["value"]]
    Should Be Equal    ${ids}    ${{[f"Bug {n}" for n in range(112, 118)]}}
    Should Be Empty    ${json["protocol"]["errors"]}
    Should Be Empty    ${json["protocol"]["generalErrors"]}

A Create Is Refused And The File Stays As It Was
    ${before}=    File Digest    ${EXCEL_DEFECT_FILE}
    ${body}=    Car Defect Body    Must not be written
    ${response}=    Post Project Defect Create    project=${project}    body=${body}
    ${json}=    Set Variable    ${response.json()}
    Should Be Equal    ${json["value"]}    ${None}
    Should Not Be Empty    ${json["protocol"]["errors"]}
    ${after}=    File Digest    ${EXCEL_DEFECT_FILE}
    Should Be Equal    ${after}    ${before}
