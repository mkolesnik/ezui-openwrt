Feature: Add network client validation
  Background:
    Given I am logged in as admin

  Scenario: A blank network keeps its ports, Delete, and static internet label rules
    When I open the network page
    And I click Add network
    Then the blank network should keep the WAN port disabled
    And the blank network should have no Delete control
    And the blank network internet label should read "Allow internet access"
    And the blank network internet switch should be off
    When I toggle internet access on the blank network
    Then the blank network internet switch should be on

  Scenario: A plain network allows no ports
    When I open the network page
    And I click Add network
    Given the blank network has VLAN off
    When I try to save the blank network with name only
    Then I should see a network card for zzporttest1
    When I delete the network card zzporttest1

  @slow
  Scenario: A pool-less wide subnet keeps representable pool choices
    When I open the network page
    And a disposable pool-less /15 network exists
    Then the pool-less network should show DHCP off
    And the pool-less network should offer third octets 1 through 254
    And I delete the pool-less network

  @slow
  Scenario: A custom network can be edited and used by a client
    When I open the network page
    And I create a disposable custom network
    Then the custom network should have a network card
    When I rename the custom network
    Then the renamed custom network should have a network card
    When I change the custom network address
    Then the custom network address should be updated
    When I add a fixed address to the custom network
    Then the fixed address should be visible on the custom network
    When I attach a dummy client to the custom network
    Then the dummy client should appear on the custom network
    When I toggle DHCP on the custom network off and on
    Then the custom network DHCP should be on
    When I turn on internet access on the custom network
    Then the custom network internet access should be allowed
    When I change the custom network pool through the visible picker
    Then the stored pool should match the visible range
    When I change the custom network pool without saving
    Then the visible picker should show the changed range
    When I cancel the custom network DHCP field edit
    Then the visible picker should show the saved range
    When I reopen the custom network DHCP field
    Then the visible picker should show the saved range
    When I change the custom network pool to 20 through 59 and save
    Then the stored pool should match 20 through 59
    When I delete the custom network
    Then the custom network should be gone
