*** Settings ***
Documentation       The legacy sample: car_config.xls served with the ExcelWrapper.properties
...                 the Java connector shipped, plus the readonly=true an .xls needs.

Resource            ../../resources/excel_service.resource

Suite Setup         Start Excel Defect Service    xls
Suite Teardown      Stop Excel Defect Service
