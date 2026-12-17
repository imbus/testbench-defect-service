*** Settings ***
Documentation       An .xlsx workbook, read and written both ways.

Resource            ../../resources/excel_service.resource

Suite Setup         Start Excel Defect Service    xlsx
Suite Teardown      Stop Excel Defect Service
