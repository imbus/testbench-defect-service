*** Settings ***
Documentation       A CSV file whose defects start after a blank line.

Resource            ../../resources/excel_service.resource

Suite Setup         Start Excel Defect Service    csv
Suite Teardown      Stop Excel Defect Service
