@smoke
Feature: Settings actions
  Background:
    Given I am logged in as admin

  Scenario: Settings cards follow the product order and General enforces hostname and SSH UX
    When I open the settings page
    Then settings cards should be ordered General, Password, Time settings, and Backup and restart
    And there should be no NTP server control on settings
    And Backup and restart actions should show icons and visible labels
    And settings cards should have no Edit controls
    And field edit labels should use the original non-bold style with colons
    And Week starts on should be a direct select labeled with a colon
    And hostname should enforce the OpenWrt hostname limit
    And the General card should show its controls without an Advanced control
    And SSH options should have help controls
    And SSH should use the common dimmed-or-editable switch
    And SSH Keys should appear only when SSH is on

  Scenario: Trusted local DNS domains toggle saves dnsmasq and adblock entries immediately
    When I open the settings page
    Then the trusted DNS domains help should explain development use and LAN risk
    When I turn on trusted local DNS domains
    Then trusted local DNS domains should be on
    And trusted DNS domains should be present in dnsmasq and adblock
    When I turn off trusted local DNS domains
    Then trusted local DNS domains should be off
    And trusted DNS domains should be absent from dnsmasq and adblock

  Scenario: SSH password login switch confirms disabling and saves both Dropbear options immediately
    When I open the settings page
    Then SSH password login should be on
    When I click the SSH password login switch
    Then SSH password login should stay on with a confirmation toast
    When I click the SSH password login switch again
    Then SSH password login should be off
    And both Dropbear password login options should be off
    When I click the SSH password login switch
    Then SSH password login should be on
    And both Dropbear password login options should be on

  Scenario: Hostname saves on direct action and preserves SSH settings
    When I open the settings page
    Then SSH access should be on
    When I change the hostname and save
    Then the hostname should match UCI
    When I open the settings page
    Then the hostname should match the saved value
    And SSH access should be on
    And the saved router hostname should resolve in local DNS
    When I restore the hostname
    Then the hostname should match the original value after reload

  Scenario: Password field editor reveals its toggle options card with live rules and cancel
    When I open the settings page
    Then the current password row should show a mask or empty marker
    And the password field edit toggle options card should be hidden
    When I edit the password field
    Then New password and Repeat new password should each have an eye control
    And the new password fields and text should live in the edit toggle options card
    And the same live rules as first run should apply
    When I type a new password without saving
    And I reveal the new password
    When I cancel the password edit
    Then the password field edit toggle options card should be hidden
    And password fields should be reset and hidden

  Scenario: Week start persists after direct save
    When I flip the Week starts setting and save
    Then Week starts should match the flipped value after reload
    When I restore the Week starts setting
    Then Week starts should match the original value after reload

  Scenario: Restart requires deliberate confirmation
    When I open the settings page
    And I click Restart on the settings page
    Then Restart should arm with its label unchanged
    And Restart should restore after confirm expiry

  Scenario: Sync applies browser timezone immediately
    When I open the settings page
    And I sync time from a New York browser
    Then the sync request should use America/New_York and the current clock

  Scenario: SSH key enable and timer controls work immediately
    When I open the settings page
    And I add a disposable SSH key
    And I set a temporary access timer for the disposable SSH key
    Then the disposable SSH key should show a temporary access timer
    When I disable the disposable SSH key
    Then the disposable SSH key should be disabled
    When I enable the disposable SSH key
    Then the disposable SSH key should be enabled without a timer
    When I set a temporary access timer for the disposable SSH key
    And I remove the disposable SSH key timer
    Then the disposable SSH key should be enabled without a timer

  Scenario: SSH key last-key guard warns and confirms immediate disable
    When I open the settings page
    And I leave only the last enabled SSH key enabled
    And I choose a 1-hour timer for the last enabled SSH key
    Then the only enabled SSH key timer warning should be available
    When I click the last enabled SSH key switch
    Then the last enabled SSH key switch should stay on with a confirmation toast
    When I click the last enabled SSH key switch again
    Then the last enabled SSH key switch should be off
    When I restore the original SSH key states
    Then the SSH key switches should match their original values

  Scenario: Quoted special SSH keys are excluded from login guard
    When I open the settings page
    And I add a disposable SSH key with a quoted special option
    Then that SSH key should be marked special
    When I remove the disposable SSH key
    Then the disposable SSH key should be gone

  Scenario: General settings SSH key add and remove
    When I open the settings page
    Then SSH access should be on
    When I add a disposable SSH key
    Then the disposable SSH key should be listed
    When I show the disposable SSH key
    Then the full disposable SSH key should be visible
    When I hide the disposable SSH key
    Then the full disposable SSH key should be hidden
    When I rename the disposable SSH key comment
    Then the disposable SSH key should be listed with the new comment
    When I remove the disposable SSH key
    Then the disposable SSH key should be gone

  Scenario: Password change updates the current password row in place
    When I open the settings page
    And I set a new disposable password
    Then the current password row should show a password input
    And the password field edit toggle options card should be hidden
    And password fields should be reset and hidden
    And the root password should be set

  Scenario: Timezone saves in place
    When I open the settings page
    And I set the timezone to UTC and save
    Then the time settings should show UTC
    When I restore the timezone
    Then the time settings should match the original UCI state
