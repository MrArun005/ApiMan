*** Settings ***
Documentation     A popup opened from inside a dialog shows on top of it, and closing it returns to the dialog as it was.
Library           Browser
Resource          ../../resources/apiman.resource
Suite Setup       Open ApiMan
Suite Teardown    Run Keywords    Close Browser    ALL    AND    Stop ApiMan Under Test
Test Tags         ui

*** Variables ***
${SETTINGS}    css=#dlg[open]
${POPUP}       css=dialog.over[open]

*** Keywords ***
Open ApiMan
    Open ApiMan Session
    Reset Workspace
    ${is_headless}=    Get Variable Value    ${HEADLESS}    ${True}
    New Browser    chromium    headless=${is_headless}
    New Context    viewport={'width': 1440, 'height': 900}
    New Page    ${BASE_URL}

Theme
    ${theme}=    Evaluate JavaScript    ${None}    document.documentElement.dataset.theme || 'system'
    RETURN    ${theme}

Click In Settings
    [Arguments]    ${label}
    Click    xpath=//dialog[@id="dlg"]//button[contains(normalize-space(), "${label}")]

Open Settings With Another Theme Previewed
    [Documentation]    Returns the theme the app had, and the one now previewed (nothing is saved yet).
    ${before}=    Theme
    Click    id=btnSettings
    Wait For Elements State    ${SETTINGS}    visible
    ${pick}=    Set Variable If    '${before}' == 'dark'    Light    Dark
    Click In Settings    ${pick}
    ${previewed}=    Theme
    Should Not Be Equal    ${before}    ${previewed}
    RETURN    ${before}    ${previewed}

*** Test Cases ***
Cookies Opens Over Settings
    [Tags]    smoke
    ${before}    ${previewed}=    Open Settings With Another Theme Previewed
    Set Suite Variable    ${BEFORE}    ${before}
    Set Suite Variable    ${PREVIEWED}    ${previewed}
    Click In Settings    Requests
    Click In Settings    Manage cookies
    Wait For Elements State    ${POPUP}    visible
    Get Text    css=dialog.over[open] h2    ==    Cookies
    Get Element States    ${SETTINGS}    contains    visible

Closing The Popup Returns To Settings As It Was
    Keyboard Key    press    Escape
    Wait For Elements State    ${POPUP}    detached
    Get Element States    ${SETTINGS}    contains    visible
    ${now}=    Theme
    Should Be Equal    ${now}    ${PREVIEWED}    msg=The theme previewed in Settings was lost when the popup closed

A Question Asked From Settings Shows At Once
    Click In Settings    Data
    Click In Settings    Change
    Wait For Elements State    ${POPUP}    visible
    Get Text    css=dialog.over[open] h2    ==    Data folder
    Click    xpath=//dialog[contains(@class, "over")]//footer//button[normalize-space()="Cancel"]
    Wait For Elements State    ${POPUP}    detached
    Get Element States    ${SETTINGS}    contains    visible

A Popup Can Open Its Own Popup
    Click In Settings    Connect an AI app
    Wait For Elements State    css=dialog.over[open] h2 >> text=AI    visible
    Get Element Count    css=dialog[open]    ==    2
    Keyboard Key    press    Escape
    Wait For Elements State    ${POPUP}    detached
    Get Element States    ${SETTINGS}    contains    visible

Cancel Then Closes Everything And Undoes The Preview
    Click    xpath=//dialog[@id="dlg"]//footer//button[normalize-space()="Cancel"]
    Wait For Elements State    css=dialog[open]    detached
    ${now}=    Theme
    Should Be Equal    ${now}    ${BEFORE}    msg=Cancel left the previewed theme on
