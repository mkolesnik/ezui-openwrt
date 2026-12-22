@smoke
Feature: Settings actions
  Background:
    Given I am logged in as admin

  Scenario: Settings cards follow the product order
    When I open the settings page
    Then settings cards should be ordered General, Password, Time settings, and Backup and restart
    And there should be no NTP server control on settings
    And Backup and restart actions should show icons and visible labels

  Scenario: Settings Advanced open states persist independently
    When I open the settings page
    Then the General and Backup and restart Advanced sections should be closed
    When I open the General Advanced section
    And I reload the settings page
    Then the General Advanced section should be open
    And the Backup and restart Advanced section should be closed
    When I open the Backup and restart Advanced section
    And I close the General Advanced section
    And I reload the settings page
    Then the General Advanced section should be closed
    And the Backup and restart Advanced section should be open

  Scenario: General settings enforce hostname and SSH UX
    When I edit the General settings card
    Then hostname should enforce the OpenWrt hostname limit
    And the General card should hide SSH controls until Advanced
    When I open the General Advanced section
    Then SSH options should have help controls
    And SSH should use the common dimmed-or-editable switch
    And SSH Keys should appear only when SSH is on

  Scenario: Trusted local DNS domains toggle saves dnsmasq and adblock entries
    When I edit the General settings card
    And I open the General Advanced section
    Then trusted local DNS domains should be off
    And the trusted DNS domains help should explain development use and LAN risk
    When I turn on trusted local DNS domains
    Then trusted local DNS domains should be on without saving
    When I cancel the General settings card
    Then trusted local DNS domains should be off
    When I edit the General settings card
    And I open the General Advanced section
    And I turn on trusted local DNS domains
    And I save the General settings card
    Then trusted local DNS domains should be on
    And trusted DNS domains should be present in dnsmasq and adblock
    When I edit the General settings card
    And I open the General Advanced section
    And I turn off trusted local DNS domains
    And I save the General settings card
    Then trusted local DNS domains should be off
    And trusted DNS domains should be absent from dnsmasq and adblock

  Scenario: SSH password login switch confirms disabling and saves both Dropbear options
    When I edit the General settings card
    And I open the General Advanced section
    Then SSH password login should be on
    When I click the SSH password login switch
    Then SSH password login should stay on with a confirmation toast
    When I cancel the General settings card
    Then SSH password login should be on
    When I edit the General settings card
    And I open the General Advanced section
    And I click the SSH password login switch
    And I click the SSH password login switch again
    Then SSH password login should be off
    When I save the General settings card
    Then both Dropbear password login options should be off
    When I restore the SSH password login setting
    Then both Dropbear password login options should be on

  Scenario: General hostname and key save together
    When I edit the General settings card
    And I change the hostname without saving
    And I add a disposable SSH key without saving
    And I save the General settings card
    Then the hostname should match UCI
    And the disposable SSH key should be listed

  Scenario: Hostname save with Advanced closed preserves SSH settings
    When I edit the General settings card
    And I add a disposable SSH key
    And I change the hostname without saving
    And I save the General settings card
    Then the disposable SSH key should be listed
    And SSH access should be on
    When I restore the hostname
    Then the hostname should match the original value after reload
    When I remove the disposable SSH key
    Then the disposable SSH key should be gone

  Scenario: General settings cancel restores the edit-start values
    When I edit the General settings card
    And I change the hostname without saving
    And I add a disposable SSH key without saving
    When I cancel the General settings card
    Then the hostname should show the value from before the edit
    And the disposable SSH key should be gone
    When I edit the General settings card
    Then the hostname should show the value from before the edit
    And the disposable SSH key should be gone
    When I change the hostname without saving
    And I add a disposable SSH key without saving
    And I save the General settings card
    Then the hostname should match UCI
    And the disposable SSH key should be listed

  Scenario: Password card uses live rules and cancel resets
    When I view the Password settings card
    Then the current password row should show a mask or empty marker
    When I click Edit on the Password settings card
    Then New password and Repeat new password should each have an eye control
    And the same live rules as first run should apply
    When I type a new password without saving
    And I reveal the new password
    When I click Cancel on the Password settings card
    Then password fields should be hidden and rule indicators reset

  Scenario: Week start persists after save
    When I flip the Week starts setting and save
    Then Week starts should match the flipped value after reload
    When I restore the Week starts setting
    Then Week starts should match the original value after reload

  Scenario: Restart requires deliberate confirmation
    When I open the settings page
    And I click Restart on the settings page
    Then the Restart label should become Confirm
    And Restart should restore after confirm expiry

  Scenario: Sync then cancel restores time settings
    When I open the settings page
    And I edit the time settings card
    Then the time settings should show the server timezone
    When I sync time from a New York browser
    Then the time settings should show America/New_York
    When I cancel the time settings card
    Then the time settings should show the original values

  Scenario: Settings cards edit independently
    When I edit the General settings card
    And I click Edit on the Password settings card
    Then both settings cards should be editing
    When I click Cancel on the Password settings card
    Then the General settings card should stay in edit mode
    And the Password settings card should leave edit mode

  Scenario: SSH key temporary access and enable switches save with General
    When I edit the General settings card
    And I add a disposable SSH key without saving
    And I choose a 1-hour timer for the disposable SSH key
    And I save the General settings card
    Then the disposable SSH key should show a temporary access timer
    When I edit the General settings card
    And I remove the disposable SSH key timer
    And I save the General settings card
    Then the disposable SSH key should be enabled without a timer
    When I edit the General settings card
    And I disable the disposable SSH key
    And I save the General settings card
    Then the disposable SSH key should be disabled
    When I edit the General settings card
    And I choose a 1-hour timer for the disposable SSH key
    And I save the General settings card
    Then the disposable SSH key should be enabled with a temporary access timer
    When I edit the General settings card
    And I disable the disposable SSH key
    And I save the General settings card
    Then the disposable SSH key should be disabled

  Scenario: SSH key enable and timer controls work from view mode
    When I open the settings page
    And I add a disposable SSH key
    And I set a temporary access timer for the disposable SSH key from view
    Then the disposable SSH key should show a temporary access timer
    When I disable the disposable SSH key from view
    Then the disposable SSH key should be disabled
    When I enable the disposable SSH key from view
    Then the disposable SSH key should be enabled without a timer
    When I set a temporary access timer for the disposable SSH key from view
    And I remove the disposable SSH key timer from view
    Then the disposable SSH key should be enabled without a timer
    When I disable the disposable SSH key from view
    Then the disposable SSH key should be disabled

  Scenario: SSH key last-key guard warns and Cancel restores draft switches
    When I edit the General settings card
    And I leave only the last enabled SSH key enabled in the draft
    And I choose a 1-hour timer for the last enabled SSH key
    Then the only enabled SSH key timer warning should be available before save
    When I click the last enabled SSH key switch
    Then the last enabled SSH key switch should stay on with a confirmation toast
    When I click the last enabled SSH key switch again
    Then the last enabled SSH key switch should be off
    When I cancel the General settings card
    Then the SSH key switches should match their edit-start values

  Scenario: Quoted special draft SSH keys are excluded from login guard
    When I edit the General settings card
    And I add a draft SSH key with a quoted special option
    Then that draft SSH key should be marked special
    When I cancel the General settings card
    Then the disposable SSH key should be gone

  Scenario: General settings SSH key add and remove
    When I edit the General settings card
    Then SSH access should be on
    When I add a disposable SSH key
    Then the disposable SSH key should be listed
    When I show the disposable SSH key
    Then the full disposable SSH key should be visible
    When I hide the disposable SSH key
    Then the full disposable SSH key should be hidden
    When I rename the disposable SSH key comment
    And I save the General settings card
    Then the disposable SSH key should be listed with the new comment
    When I edit the General settings card
    And I type a new disposable SSH key comment
    And I save the General settings card
    Then the disposable SSH key should be listed with the new comment
    When I remove the disposable SSH key
    Then the disposable SSH key should be gone

  Scenario: Password change shows a mask after reload
    When I open the settings page
    And I click Edit on the Password settings card
    And I type a new password without saving
    When I click Cancel on the Password settings card
    Then password fields should be hidden and rule indicators reset
    When I click Edit on the Password settings card
    And I set a new disposable password
    Then the current password row should show a mask

  Scenario: Hostname saves and reloads
    When I change the hostname and save
    Then the hostname should match UCI
    When I open the settings page
    Then the hostname should match the saved value
    And the saved router hostname should resolve in local DNS
    When I restore the hostname
    Then the hostname should match the original value after reload

  Scenario: Timezone saves and reloads
    When I open the settings page
    And I edit the time settings card
    And I set the timezone to UTC and save
    Then the time settings should show UTC
    When I open the settings page
    And I edit the time settings card
    And I sync time from a New York browser
    And I save the time settings card
    Then the time settings should match UCI
    When I restore the timezone
    Then the time settings should match the original UCI state
