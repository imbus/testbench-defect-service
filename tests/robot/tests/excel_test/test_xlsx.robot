*** Settings ***
Documentation       Reads and writes of an .xlsx workbook. The tests run in order: each one
...                 starts from what the one before left in the file.

Library             ../../resources/APIKeywords.py
Library             ../../resources/ExcelFixture.py
Library             Collections
Resource            ../../resources/excel_service.resource


*** Variables ***
${project}      car_config


*** Test Cases ***
Settings Describe The System With Its Version
    ${response}=    Get Settings
    ${json}=    Set Variable    ${response.json()}
    Should Be Equal    ${json["name"]}    Excel
    Should Be Equal    ${json["description"]}    Excel - 1.0
    Should Not Be True    ${json["readonly"]}

Projects Are The Folders Of The Data Directory
    ${response}=    Get Projects
    Should Be Equal    ${response.json()}    ${{["car_config"]}}

Every Defect Is Read Without A Complaint
    ${response}=    Get Project Defects    project=${project}    body=${excel_sync_context}
    ${json}=    Set Variable    ${response.json()}
    ${ids}=    Evaluate    [defect["id"] for defect in $json["value"]]
    Should Be Equal    ${ids}    ${{["Bug 112", "Bug 113", "Bug 114"]}}
    Should Be Empty    ${json["protocol"]["errors"]}
    Should Be Empty    ${json["protocol"]["successes"]}
    ${first}=    Set Variable    ${json["value"][0]}
    ${udfs}=    Evaluate    {udf["name"]: udf["value"] for udf in $first["userDefinedFields"]}
    Should Be Equal    ${udfs}    ${{{"attributes": "efficient", "isOpen": "true"}}}

Create Appends A Row With The Next Id
    ${body}=    Car Defect Body    Created by Robot
    ${response}=    Post Project Defect Create    project=${project}    body=${body}
    Should Be Equal    ${response.json()["value"]}    Bug 115
    ${row}=    Workbook Row    ${EXCEL_DEFECT_FILE}    5
    Should Be Equal    ${row}[0]    Bug 115
    Should Be Equal    ${row}[1]    Created by Robot
    # The last-edited value is a real date cell, not text.
    Should Be True    isinstance($row[6], datetime.datetime)

Update Writes Only Its Own Row
    ${before}=    Workbook Row    ${EXCEL_DEFECT_FILE}    2
    ${body}=    Car Defect Body    Price is still zero    status=Done    priority=NiceToHave    class=Error
    ${response}=    Put Project Defect Update    project=${project}    defect_id=Bug 113    body=${body}
    Should Not Be Empty    ${response.json()["successes"]}
    ${row}=    Workbook Row    ${EXCEL_DEFECT_FILE}    3
    Should Be Equal    ${row}[1]    Price is still zero
    Should Be Equal    ${row}[3]    Done
    ${after}=    Workbook Row    ${EXCEL_DEFECT_FILE}    2
    Should Be Equal    ${after}    ${before}

A Status Change No Transition Allows Is Refused
    ${body}=    Car Defect Body    Discount wrong    status=Done
    ${response}=    Put Project Defect Update    project=${project}    defect_id=Bug 112    body=${body}
    Should Not Be Empty    ${response.json()["errors"]}
    ${row}=    Workbook Row    ${EXCEL_DEFECT_FILE}    2
    Should Be Equal    ${row}[3]    New

Extended View Shows The Configured Attributes
    ${response}=    Get Project Extended Defects    project=${project}    defect_id=Bug 113
    ...    body=${excel_sync_context}
    ${attributes}=    Set Variable    ${response.json()["attributes"]}
    Should Be Equal    ${attributes["title"]}    Price is still zero
    Should Be Equal    ${attributes["attributes"]}    usable

Delete Clears The Row And Leaves It In Place
    ${rows}=    Workbook Row Count    ${EXCEL_DEFECT_FILE}
    ${body}=    Car Defect Body    Discount wrong
    ${response}=    Post Project Defect Delete    project=${project}    defect_id=Bug 112    body=${body}
    Should Not Be Empty    ${response.json()["successes"]}
    ${cleared}=    Workbook Row    ${EXCEL_DEFECT_FILE}    2
    Should Be True    all(value is None for value in $cleared)
    ${next}=    Workbook Row    ${EXCEL_DEFECT_FILE}    3
    Should Be Equal    ${next}[0]    Bug 113
    ${rows_after}=    Workbook Row Count    ${EXCEL_DEFECT_FILE}
    Should Be Equal    ${rows_after}    ${rows}

The Cleared Row Is Not Reported On The Next Read
    ${response}=    Get Project Defects    project=${project}    body=${excel_sync_context}
    ${json}=    Set Variable    ${response.json()}
    ${ids}=    Evaluate    [defect["id"] for defect in $json["value"]]
    Should Be Equal    ${ids}    ${{["Bug 113", "Bug 114", "Bug 115"]}}
    Should Be Empty    ${json["protocol"]["generalWarnings"]}
