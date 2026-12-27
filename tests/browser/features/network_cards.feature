@smoke
Feature: Network cards
  Background:
    Given I am logged in as admin

  Scenario: Network cards follow the common field order and port ownership
    When I open the network page
    Then WAN should appear before LAN
    And Devices seen should not appear on WAN
    And the LAN card should include Devices seen
    And network port labels should show plug icons
    And physical port labels should not include bridge names such as "br-lan"
    When I edit the WAN port field
    Then the LAN port should be selectable on the WAN card

  Scenario: WAN mode uses exact labels and field behavior
    When I open the network page
    And WAN is displayed in DHCP mode
    Then its mode should read "Get settings from ISP automatically (DHCP)"
    And the WAN static field card should be hidden while DHCP is on
    When I edit the WAN address settings
    And I set WAN to static address mode
    Then its mode should still read "Get settings from ISP automatically (DHCP)"
    And WAN IP gateway and DNS fields should be editable
    And blank WAN DNS readouts should say "Default"
    And the WAN DNS help should live inside the static field card

  Scenario: LAN lease time offers the OpenWrt options
    When I open the network page
    And I edit the LAN DHCP settings
    And I open Advanced on the LAN card
    Then Lease time should offer 1h, 2h, 4h, 8h, 12h, 1d, 3d, 1w, 2w, and 1m
    And the LAN IPv6 switch should be last in the DHCP card
    And the LAN Advanced section should not include VLAN controls

  Scenario: LAN lease time and fixed address save through the card
    When I change the LAN lease time and save
    Then the LAN lease time should be stored in UCI
    When I open the network page
    And I edit the LAN DHCP settings
    And I open Advanced on the LAN card
    Then the LAN lease time should show the saved value
    When I add a fixed address on the LAN card
    Then that fixed address should be stored in UCI
    And the fixed address name should resolve in local DNS
    When I edit that fixed address on the LAN card
    Then the edited fixed address should be stored in UCI
    And the fixed address name should resolve in local DNS
    When I remove that fixed address from the LAN card
    Then that fixed address should be gone from UCI
    When I restore the LAN lease time
    Then the LAN lease time should match the original UCI state

  Scenario: Cancel restores the LAN field after an edit and animates cards back
    When I open the network page
    And I edit the LAN DHCP settings
    And I open Advanced on the LAN card
    And I turn off the LAN DHCP switch
    And I cancel the LAN field edit
    Then the LAN field should leave edit mode
    And the LAN DHCP switch should match its value before the edit
    And the LAN DHCP card should animate open again

  Scenario: Opening another network field cancels the open field edit
    When I open the network page
    Then the LAN card should show read-only fields with edit controls
    When I edit the LAN DHCP settings
    And I turn off the LAN DHCP switch
    And I try to edit the LAN network field
    Then only the LAN network field should be editing
    And no toast should be shown
    And the LAN DHCP switch should match its value before the edit
    When I cancel the LAN field edit
    Then the LAN field should leave edit mode

  Scenario: Cancel keeps presentation preferences
    When I open the network page
    And I edit the LAN DHCP settings
    And I open Advanced on the LAN card
    And I set the LAN seen filter to 6
    And I turn off the LAN DHCP switch
    When I cancel the LAN field edit
    Then the LAN field should leave edit mode
    And the LAN DHCP switch should match its value before the edit
    And Advanced should stay open on the LAN card
    And the LAN seen filter should stay at 6

  Scenario: WAN port choice is submitted without changing it
    When I edit the WAN port field
    And I save WAN without changing its port
    Then that WAN port should remain selected

  Scenario: WAN address mode saves as static and returns to DHCP
    When I open the network page
    And WAN is displayed in DHCP mode
    When I save WAN with its current address as static
    Then WAN should be stored as static with that address
    When I restore WAN to DHCP
    Then WAN should be stored as DHCP and get its address back
