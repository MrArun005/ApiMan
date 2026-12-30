*** Settings ***
Documentation     ApiMan's page in a real browser (Browser library / Playwright).
Library           Browser
Resource          ../../resources/apiman.resource
Suite Setup       Open ApiMan
Suite Teardown    Run Keywords    Close Browser    ALL    AND    Stop ApiMan Under Test
Test Tags         ui

*** Keywords ***
Open ApiMan
    Open ApiMan Session
    Reset Workspace
    ${is_headless}=    Get Variable Value    ${HEADLESS}    ${True}
    New Browser    chromium    headless=${is_headless}
    New Context    viewport={'width': 1440, 'height': 900}
    New Page    ${BASE_URL}

Remove The Demo
    [Documentation]    Closes the demo's tab and deletes its collection and environment, so the next tests start clean.
    Click    css=#tabstrip .rtab    button=right
    Click    css=#popover .mi >> text="Close all tabs"
    Wait For Elements State    css=[data-act="new-request"]    visible
    ${cols}=    GET On Session    apiman    /api/collections
    FOR    ${c}    IN    @{cols.json()}
        IF    $c['name'] == 'ApiMan demo'    DELETE On Session    apiman    /api/collections/${{urllib.parse.quote($c['id'], safe='')}}
    END
    ${envs}=    GET On Session    apiman    /api/environments
    FOR    ${e}    IN    @{envs.json()}
        IF    $e['name'] == 'ApiMan demo'    DELETE On Session    apiman    /api/environments/${{urllib.parse.quote($e['id'], safe='')}}
    END
    Reset Workspace

*** Test Cases ***
Welcome Screen Offers A First Request
    [Tags]    smoke
    Get Title    ==    ApiMan
    Get Text    css=#welcomeInner h1    matches    Send your first request|No request open
    Get Element States    css=[data-act="new-request"]    contains    visible

Trying The Demo Sends A Request That Passes Its Tests
    [Documentation]    Try the demo on the welcome screen adds the demo shop's collection and environment and opens a
    ...    request ready to send; it answers from this computer and its tests pass. The samples are removed afterwards.
    Click    css=[data-act="demo"]
    Wait For Elements State    id=url    visible    timeout=10s
    Get Text    id=reqName    ==    List products
    Click    id=btnSend
    Wait For Elements State    css=#respStatus .status-code    visible    timeout=15s
    Get Text    css=#respStatus .status-code    matches    ^200\\b
    Get Text    id=cntRTests    contains    2/2
    [Teardown]    Remove The Demo

New Request Opens The Editor
    Click    css=[data-act="new-request"]
    Wait For Elements State    id=url    visible
    Fill Text    id=url    https://api.example.test/users?page=2
    Get Attribute    id=reqbar    data-method    ==    GET
    ${keys}=    Evaluate JavaScript    ${None}    [...document.querySelectorAll('#paramsKv input')].map((i) => i.value)
    Should Contain    ${keys}    page

Method Change Recolours The Request Bar
    Select Options By    id=method    value    POST
    Get Attribute    id=reqbar    data-method    ==    POST

Theme Switches Between Light And Dark
    ${before}=    Evaluate JavaScript    ${None}    document.documentElement.dataset.theme || 'system'
    Click    id=btnTheme
    ${after}=    Evaluate JavaScript    ${None}    document.documentElement.dataset.theme || 'system'
    Should Not Be Equal    ${before}    ${after}

Settings Open And Close
    Click    id=btnSettings
    Wait For Elements State    css=dialog[open]    visible
    Keyboard Key    press    Escape
    Wait For Elements State    css=dialog[open]    detached

Settings Close With An Out-Of-Range Size Typed
    [Documentation]    A number outside a field's range (found by tools/monkey-check.mjs) never stops Settings from closing.
    Click    id=btnSettings
    Wait For Elements State    css=dialog[open]    visible
    Fill Text    css=dialog[open] input[aria-label="Code and body text size (px)"]    0
    Click    css=dialog[open] .dlg-head button[aria-label="Close"]
    Wait For Elements State    css=dialog[open]    detached    timeout=3s

